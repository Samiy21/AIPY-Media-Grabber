"""AIPY Media Grabber — PyWebView Desktop Application Entrypoint."""

from __future__ import annotations

import hashlib
import json
import os
# Prevent Intel Fortran/OpenMP/MKL (faster-whisper/ctranslate2) from aborting the Windows process on Ctrl-C events.
os.environ.setdefault("FOR_DISABLE_CONSOLE_CTRL_HANDLER", "1")

import random
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from backend.analyzer import analyze_url, clear_analyze_cache, _get_ytdlp
from backend.downloader import QueueManager
from backend.env_check import check_environment, install_missing_packages, update_ytdlp
from backend.fb_scanner import scan_facebook_page_reels
from backend.fb_transcript import (
    download_whisper_model,
    export_individual_transcripts_txt,
    export_ranked_csv,
    export_ranked_transcripts_md,
    extract_hook_line,
    extract_reel_transcript,
    get_whisper_status,
)
from backend.ig_scanner import scan_instagram_profile_reels
from backend.ig_session import (
    clear_ig_session,
    get_ig_cookies_file,
    get_ig_session_status,
    get_webview_storage_dir,
    import_ig_cookies_file,
    parse_facebook_cookies_metadata,
    parse_netscape_cookies_metadata,
    write_netscape_cookies,
)
from backend.reel_enricher import fetch_reel_metadata
from backend.reel_stream import ReelStreamProxy
from backend.reels_projects import ReelsProjectStore
from backend.storage import StorageManager
from backend.studio_bridge import list_studio_projects, send_file_to_project
from backend.updater import check_for_updates, download_installer, launch_silent_installer
from backend.utils import extract_urls_from_text, fetch_thumbnail_data_url, read_windows_clipboard_text, safe_filename
from backend.version import APP_VERSION, GITHUB_REPO

def _resource_base_dir() -> Path:
    """Return resource root directory (PyInstaller bundle or source root)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)  # type: ignore[attr-defined]
    return Path(__file__).resolve().parent


BASE_DIR = _resource_base_dir()
UI_INDEX = BASE_DIR / "ui" / "index.html"
APP_ICON = BASE_DIR / "assets" / "app.ico"


class GrabberApi:
    """Thread-safe bridge exposed to JavaScript via window.pywebview.api."""

    def __init__(self) -> None:
        try:
            _get_ytdlp()
        except Exception:
            pass
        self.storage = StorageManager()
        self.reels_projects = ReelsProjectStore()
        self.reel_stream = ReelStreamProxy()
        self._window: Any = None
        self._window_lock = threading.Lock()
        self._ig_login_window: Any = None
        self._ig_login_lock = threading.Lock()
        self._closing_event = threading.Event()
        self._teardown_lock = threading.Lock()
        self._tearing_down = False
        self._is_maximized = False
        self._fb_scan_lock = threading.Lock()
        self._fb_scan_stop: threading.Event | None = None
        self._fb_scan_thread: threading.Thread | None = None
        self._enrich_lock = threading.Lock()
        self._enrich_gen = 0
        self._enrich_stop: threading.Event | None = None
        self._enrich_project_id = ""
        self._enrich_thread: threading.Thread | None = None
        self._fb_export_lock = threading.Lock()
        self._fb_export_cancel: threading.Event | None = None
        self._fb_export_thread: threading.Thread | None = None
        self._update_lock = threading.Lock()
        self._update_running = False
        self.queue = QueueManager(self.storage, on_update=self._on_job_update)
        self._sync_ig_cookies_from_settings()

    def _sync_ig_cookies_from_settings(self) -> dict[str, Any]:
        """Auto-migrate legacy cookies_file with Instagram session into dedicated ig_cookies_file + active IG session."""
        settings = self.storage.get_settings()
        ig_file = str(settings.get("ig_cookies_file") or "").strip()
        legacy = str(settings.get("cookies_file") or "").strip()

        if not ig_file and legacy and os.path.isfile(legacy):
            if parse_netscape_cookies_metadata(legacy).get("connected"):
                import_ig_cookies_file(legacy)
                patch: dict[str, Any] = {"ig_cookies_file": legacy, "cookies_file": ""}
                if settings.get("cookies_browser") == "cookies_file":
                    patch["cookies_browser"] = "none"
                settings = self.storage.update_settings(patch)
                ig_file = legacy

        if ig_file and os.path.isfile(ig_file) and not get_ig_session_status().get("connected"):
            import_ig_cookies_file(ig_file)

        return get_ig_session_status(fallback_cookies_file=ig_file)

    def attach_window(self, window: Any) -> None:
        with self._window_lock:
            self._window = window
        window.events.closing += self._on_window_closing
        window.events.closed += self._on_window_closed

    def _teardown_resources(self) -> None:
        with self._teardown_lock:
            if self._tearing_down:
                return
            self._tearing_down = True
        self._closing_event.set()
        self.stop_fb_scan()
        self._stop_background_enrichment()
        self.cancel_fb_transcript_export()
        with self._ig_login_lock:
            ig_win = self._ig_login_window
            self._ig_login_window = None
        if ig_win is not None:
            try:
                ig_win.destroy()
            except Exception:
                pass
        try:
            self.queue.shutdown()
        except Exception:
            pass
        try:
            self.reel_stream.stop()
        except Exception:
            pass

    def _on_window_closing(self) -> None:
        self._teardown_resources()

    def _on_window_closed(self) -> None:
        with self._window_lock:
            self._window = None
        self._teardown_resources()

    def _safe_eval_js(self, script: str) -> None:
        if self._closing_event.is_set():
            return
        with self._window_lock:
            win = self._window
        if win is None or self._closing_event.is_set():
            return
        try:
            win.evaluate_js(script)
        except Exception:
            pass

    def _on_job_update(self, job_dict: dict[str, Any]) -> None:
        payload = json.dumps(job_dict, ensure_ascii=False)
        self._safe_eval_js(f"window.__onJobUpdate && window.__onJobUpdate({payload});")

    def _emit_ig_session_update(self, status: dict[str, Any]) -> None:
        payload = json.dumps(status, ensure_ascii=False)
        self._safe_eval_js(
            f"window.__onInstagramSessionUpdate && window.__onInstagramSessionUpdate({payload});"
        )

    def get_bootstrap(self) -> dict[str, Any]:
        ig_status = self._sync_ig_cookies_from_settings()
        settings = self.storage.get_settings()
        return {
            "app_version": APP_VERSION,
            "github_repo": GITHUB_REPO,
            "environment": check_environment(),
            "settings": settings,
            "queue": self.queue.list_jobs(),
            "history": self.storage.get_history(),
            "studio": list_studio_projects(settings.get("studio_root", "")),
            "instagram_session": ig_status,
            "facebook_session": parse_facebook_cookies_metadata(settings.get("fb_cookies_file", "")),
            "reels_projects": self.reels_projects.list_projects(),
            "active_reels_project": self.reels_projects.load_last_active_project(),
            "whisper_status": get_whisper_status(settings.get("whisper_model", "base")),
        }

    def get_app_version(self) -> dict[str, Any]:
        return {"ok": True, "version": APP_VERSION, "repo": GITHUB_REPO}

    def check_app_update(self) -> dict[str, Any]:
        return check_for_updates(current_version=APP_VERSION, repo=GITHUB_REPO)

    def start_app_update(self, download_url: str, sha256_url: str = "") -> dict[str, Any]:
        with self._update_lock:
            if self._update_running:
                return {"ok": False, "error": "An update download is already in progress."}
            self._update_running = True

        def _emit_upd(payload: dict[str, Any]) -> None:
            data = json.dumps(payload, ensure_ascii=False)
            self._safe_eval_js(f"window.__onAppUpdateProgress && window.__onAppUpdateProgress({data});")

        def _worker() -> None:
            try:
                dl_res = download_installer(download_url, sha256_url=sha256_url, on_progress=_emit_upd)
                if not dl_res.get("ok"):
                    _emit_upd({"stage": "error", "error": dl_res.get("error", "Update failed.")})
                    return
                launch_res = launch_silent_installer(dl_res["installer_path"])
                if not launch_res.get("ok"):
                    _emit_upd({"stage": "error", "error": launch_res.get("error", "Could not launch installer.")})
                    return
                _emit_upd({"stage": "installing", "percent": 100, "message": "Restarting to finish update..."})
                time.sleep(0.9)
                self.close_window()
            finally:
                with self._update_lock:
                    self._update_running = False

        threading.Thread(target=_worker, daemon=True, name="app-updater").start()
        return {"ok": True}

    def check_environment(self) -> dict[str, Any]:
        return check_environment()

    def install_missing_packages(self) -> dict[str, Any]:
        return install_missing_packages()

    def update_ytdlp(self) -> dict[str, Any]:
        active_jobs = [
            j for j in self.queue.list_jobs() if j.get("status") in ("queued", "downloading", "processing")
        ]
        if active_jobs:
            return {
                "ok": False,
                "message": "Wait for active downloads to finish before updating yt-dlp.",
                "environment": check_environment(),
            }
        return update_ytdlp()

    def analyze_url(
        self,
        url: str,
        cookies_browser: str = "none",
        cookies_file: str = "",
    ) -> dict[str, Any]:
        settings = self.storage.get_settings()
        effective_file = cookies_file or settings.get("cookies_file", "")
        fb_file = settings.get("fb_cookies_file", "")
        return analyze_url(url, cookies_browser, cookies_file=effective_file, fb_cookies_file=fb_file)

    def get_instagram_session(self) -> dict[str, Any]:
        settings = self.storage.get_settings()
        return get_ig_session_status(fallback_cookies_file=settings.get("ig_cookies_file", ""))

    def connect_instagram(self, force_relogin: bool = False) -> dict[str, Any]:
        """Open an embedded WebView2 window for 1-click Instagram login and cookie capture."""
        import webview  # type: ignore

        with self._window_lock:
            main_win = self._window
        if main_win is None or self._closing_event.is_set():
            return {"ok": False, "error": "Window is not active."}

        with self._ig_login_lock:
            existing = self._ig_login_window
        if existing is not None:
            return {"ok": True, "already_open": True}

        if force_relogin:
            clear_ig_session()
            clear_analyze_cache()
            self._clear_webview_instagram_cookies()

        closed_event = threading.Event()
        captured_result: dict[str, Any] = {"done": False}
        login_url = "https://www.instagram.com/accounts/login/"

        ig_win = webview.create_window(
            title="Connect Instagram — AIPY Media Grabber",
            url=login_url,
            width=480,
            height=700,
            min_size=(400, 560),
            resizable=True,
            background_color="#141415",
            text_select=True,
        )

        with self._ig_login_lock:
            self._ig_login_window = ig_win

        def on_ig_closed() -> None:
            closed_event.set()
            with self._ig_login_lock:
                if self._ig_login_window is ig_win:
                    self._ig_login_window = None
            if not captured_result.get("done"):
                status = get_ig_session_status()
                status["cancelled"] = not status.get("connected", False)
                self._emit_ig_session_update(status)

        ig_win.events.closed += on_ig_closed

        def watch_cookies() -> None:
            time.sleep(1.2)
            while not closed_event.is_set() and not self._closing_event.is_set():
                try:
                    raw_cookies = ig_win.get_cookies()
                except Exception:
                    raw_cookies = None
                if raw_cookies:
                    meta = write_netscape_cookies(raw_cookies)
                    if meta.get("connected"):
                        captured_result["done"] = True
                        clear_analyze_cache()
                        self._emit_ig_session_update(meta)
                        try:
                            ig_win.destroy()
                        except Exception:
                            pass
                        return
                closed_event.wait(timeout=1.1)

        watcher = threading.Thread(target=watch_cookies, daemon=True, name="ig-cookie-watch")
        watcher.start()
        return {"ok": True, "opened": True}

    def _clear_webview_instagram_cookies(self) -> None:
        with self._window_lock:
            win = self._window
        if win is None:
            return
        try:
            from webview.platforms.winforms import BrowserView  # type: ignore
            import System  # type: ignore

            browser = BrowserView.instances.get(win.uid)
            if browser is None or getattr(browser, "IsDisposed", False) or not getattr(browser, "IsHandleCreated", False):
                return
            wv = getattr(getattr(browser, "webview", None), "webview", None)
            if wv is None or getattr(wv, "CoreWebView2", None) is None:
                return
            cm = wv.CoreWebView2.CookieManager

            def _wipe() -> None:
                try:
                    cm.DeleteCookiesWithDomainAndPath("sessionid", ".instagram.com", "/")
                    cm.DeleteCookiesWithDomainAndPath("ds_user_id", ".instagram.com", "/")
                    cm.DeleteCookiesWithDomainAndPath("csrftoken", ".instagram.com", "/")
                except Exception:
                    pass

            if not getattr(browser, "IsDisposed", False) and getattr(browser, "IsHandleCreated", False):
                browser.Invoke(System.Action(_wipe))
        except Exception:
            pass

    def disconnect_instagram(self) -> dict[str, Any]:
        status = clear_ig_session()
        self.storage.update_settings({"ig_cookies_file": ""})
        self._clear_webview_instagram_cookies()
        clear_analyze_cache()
        self._emit_ig_session_update(status)
        return {"ok": True, "instagram_session": status, "settings": self.storage.get_settings()}

    def pick_ig_cookies_file(self) -> dict[str, Any]:
        import webview  # type: ignore

        with self._window_lock:
            win = self._window
        if win is None or self._closing_event.is_set():
            return {"ok": False, "error": "Window is not active."}

        dialog_type = getattr(webview, "OPEN_DIALOG", None)
        if dialog_type is None and hasattr(webview, "FileDialog"):
            dialog_type = webview.FileDialog.OPEN

        result = win.create_file_dialog(
            dialog_type,
            directory=str(Path.home()),
            allow_multiple=False,
            file_types=("Instagram cookies file (*.txt)", "All files (*.*)"),
        )
        if not result:
            return {"ok": False, "cancelled": True}
        chosen = result[0] if isinstance(result, (list, tuple)) else str(result)
        if not chosen or not os.path.isfile(chosen):
            return {"ok": False, "error": "Selected Instagram cookies file could not be found."}

        ig_meta = import_ig_cookies_file(chosen)
        if not ig_meta.get("connected"):
            return {
                "ok": False,
                "error": "No active Instagram sessionid cookie found in that file. Export Instagram cookies in Netscape format.",
            }

        settings = self.storage.update_settings({"ig_cookies_file": chosen, "cookies_file": ""})
        clear_analyze_cache()
        self._emit_ig_session_update(ig_meta)
        return {"ok": True, "ig_cookies_file": chosen, "instagram_session": ig_meta, "settings": settings}

    def clear_ig_cookies_file(self) -> dict[str, Any]:
        status = clear_ig_session()
        settings = self.storage.update_settings({"ig_cookies_file": ""})
        clear_analyze_cache()
        self._emit_ig_session_update(status)
        return {"ok": True, "settings": settings, "instagram_session": status}

    def pick_cookies_file(self) -> dict[str, Any]:
        import webview  # type: ignore

        with self._window_lock:
            win = self._window
        if win is None or self._closing_event.is_set():
            return {"ok": False, "error": "Window is not active."}

        dialog_type = getattr(webview, "OPEN_DIALOG", None)
        if dialog_type is None and hasattr(webview, "FileDialog"):
            dialog_type = webview.FileDialog.OPEN

        result = win.create_file_dialog(
            dialog_type,
            directory=str(Path.home()),
            allow_multiple=False,
            file_types=("Cookies file (*.txt)", "All files (*.*)"),
        )
        if not result:
            return {"ok": False, "cancelled": True}
        chosen = result[0] if isinstance(result, (list, tuple)) else str(result)
        if not chosen or not os.path.isfile(chosen):
            return {"ok": False, "error": "Selected cookies file could not be found."}

        settings = self.storage.update_settings(
            {"cookies_file": chosen, "cookies_browser": "cookies_file"}
        )
        clear_analyze_cache()
        return {"ok": True, "cookies_file": chosen, "settings": settings}

    def pick_fb_cookies_file(self) -> dict[str, Any]:
        import webview  # type: ignore

        with self._window_lock:
            win = self._window
        if win is None or self._closing_event.is_set():
            return {"ok": False, "error": "Window is not active."}

        dialog_type = getattr(webview, "OPEN_DIALOG", None)
        if dialog_type is None and hasattr(webview, "FileDialog"):
            dialog_type = webview.FileDialog.OPEN

        result = win.create_file_dialog(
            dialog_type,
            directory=str(Path.home()),
            allow_multiple=False,
            file_types=("Facebook cookies file (*.txt)", "All files (*.*)"),
        )
        if not result:
            return {"ok": False, "cancelled": True}
        chosen = result[0] if isinstance(result, (list, tuple)) else str(result)
        if not chosen or not os.path.isfile(chosen):
            return {"ok": False, "error": "Selected Facebook cookies file could not be found."}

        settings = self.storage.update_settings({"fb_cookies_file": chosen})
        clear_analyze_cache()
        fb_meta = parse_facebook_cookies_metadata(chosen)
        return {"ok": True, "fb_cookies_file": chosen, "facebook_session": fb_meta, "settings": settings}

    def clear_fb_cookies_file(self) -> dict[str, Any]:
        settings = self.storage.update_settings({"fb_cookies_file": ""})
        clear_analyze_cache()
        return {
            "ok": True,
            "settings": settings,
            "facebook_session": parse_facebook_cookies_metadata(""),
        }

    def list_reels_projects(self) -> list[dict[str, Any]]:
        return self.reels_projects.list_projects()

    def load_reels_project(self, project_id: str) -> dict[str, Any]:
        doc = self.reels_projects.load_project(project_id)
        if not doc:
            return {"ok": False, "error": "Saved page project not found."}
        return {"ok": True, "project": doc, "projects": self.reels_projects.list_projects()}

    def delete_reels_project(self, project_id: str) -> dict[str, Any]:
        with self._enrich_lock:
            if self._enrich_project_id and self._enrich_project_id == project_id and self._enrich_stop is not None:
                self._enrich_stop.set()
                self._enrich_gen += 1
        projects = self.reels_projects.delete_project(project_id)
        active = self.reels_projects.load_last_active_project()
        return {"ok": True, "projects": projects, "active_project": active}

    def get_whisper_status(self, model_name: str = "") -> dict[str, Any]:
        m = model_name or self.storage.get_settings().get("whisper_model", "base")
        return get_whisper_status(m)

    def download_whisper_model(self, model_name: str = "") -> dict[str, Any]:
        st = self.storage.get_settings()
        m = model_name or st.get("whisper_model", "base")
        cpu_mode = st.get("whisper_cpu_mode", "balanced")
        return download_whisper_model(model_name=m, cpu_mode=cpu_mode)

    def start_fb_scan(self, page_url: str, max_reels: int = 100) -> dict[str, Any]:
        return self.start_reels_scan("facebook", page_url, max_reels=max_reels, fields=[])

    def start_reels_scan(
        self,
        platform: str,
        page_url: str,
        max_reels: int = 50,
        fields: list[str] | None = None,
        append_project_id: str = "",
    ) -> dict[str, Any]:
        plat = "instagram" if str(platform or "").strip().lower() == "instagram" else "facebook"
        selected_fields = list(fields or [])

        with self._fb_scan_lock:
            if self._fb_scan_thread and self._fb_scan_thread.is_alive():
                return {"ok": False, "error": "A Reels scan is already running."}
            stop_ev = threading.Event()
            self._fb_scan_stop = stop_ev

            settings = self.storage.get_settings()
            fb_file = str(settings.get("fb_cookies_file") or "")
            if not fb_file:
                cand = str(settings.get("cookies_file") or "")
                if cand and parse_facebook_cookies_metadata(cand).get("cookie_count", 0) > 0:
                    fb_file = cand
            ig_status = self._sync_ig_cookies_from_settings()
            ig_file = str(ig_status.get("cookies_file") or get_ig_cookies_file())

            existing_items: list[dict[str, Any]] = []
            existing_page_name = ""
            if append_project_id:
                prev_doc = self.reels_projects.load_project(append_project_id)
                if prev_doc:
                    existing_items = list(prev_doc.get("items") or [])
                    existing_page_name = str(prev_doc.get("page_name") or "")
                    if not page_url:
                        page_url = str(prev_doc.get("target_url") or "")

            target_cap = (len(existing_items) + max(1, int(max_reels or 50))) if existing_items else int(max_reels or 50)

            def _emit_prog(payload: dict[str, Any]) -> None:
                data = json.dumps(payload, ensure_ascii=False)
                self._safe_eval_js(f"window.__onFbScanProgress && window.__onFbScanProgress({data});")

            def _runner() -> None:
                try:
                    if plat == "instagram":
                        res = scan_instagram_profile_reels(
                            profile_url=page_url,
                            max_reels=target_cap,
                            ig_cookies_file=ig_file,
                            existing_items=existing_items,
                            stop_event=stop_ev,
                            on_progress=_emit_prog,
                        )
                    else:
                        res = scan_facebook_page_reels(
                            page_url=page_url,
                            max_reels=target_cap,
                            fb_cookies_file=fb_file,
                            existing_items=existing_items,
                            stop_event=stop_ev,
                            on_progress=_emit_prog,
                        )
                except Exception as exc:
                    res = {"ok": False, "platform": plat.title(), "error": str(exc), "items": []}

                if res.get("ok") and res.get("items"):
                    saved_doc = self.reels_projects.save_project(
                        platform=plat,
                        page_name=res.get("page_name") or existing_page_name or f"{plat.title()} Page",
                        target_url=res.get("target_url") or page_url,
                        items=res["items"],
                        project_id=append_project_id or "",
                        merge_existing=True,
                    )
                    res["project_id"] = saved_doc["project_id"]
                    res["project"] = saved_doc
                    res["projects"] = self.reels_projects.list_projects()
                    res["items"] = saved_doc["items"]

                payload = json.dumps(res, ensure_ascii=False)
                self._safe_eval_js(f"window.__onFbScanDone && window.__onFbScanDone({payload});")

                if res.get("ok") and res.get("project"):
                    # Account Safety Shield: bulk scan only enriches lightweight fields; Top Comments run on-demand in Studio
                    enrich_fields = [f for f in selected_fields if f in ("caption", "date", "likes")]
                    if enrich_fields and not stop_ev.is_set() and not self._closing_event.is_set():
                        self._start_background_enrichment(
                            res["project"]["project_id"],
                            res["project"]["items"],
                            enrich_fields,
                            stop_ev,
                        )

            th = threading.Thread(target=_runner, daemon=True, name="reels-hub-scan")
            self._fb_scan_thread = th
            th.start()
            return {"ok": True}

    def _stop_background_enrichment(self) -> None:
        with self._enrich_lock:
            self._enrich_gen += 1
            if self._enrich_stop is not None:
                self._enrich_stop.set()
            self._enrich_stop = None
            self._enrich_project_id = ""

    def _start_background_enrichment(
        self,
        project_id: str,
        items: list[dict[str, Any]],
        fields: list[str],
        stop_ev: threading.Event,
    ) -> None:
        """Polite sequential metadata enricher updating cards live without spawning concurrent WebView2 windows."""
        settings = self.storage.get_settings()
        cookies_browser = settings.get("cookies_browser", "none")
        cookies_file = settings.get("cookies_file", "")
        fb_cookies_file = settings.get("fb_cookies_file", "")

        # Cancel any previous enrichment worker before starting a new one.
        with self._enrich_lock:
            if self._enrich_stop is not None:
                self._enrich_stop.set()
            self._enrich_gen += 1
            my_gen = self._enrich_gen
            my_stop = threading.Event()
            self._enrich_stop = my_stop
            self._enrich_project_id = project_id

        def _is_cancelled() -> bool:
            if stop_ev.is_set() or my_stop.is_set() or self._closing_event.is_set():
                return True
            with self._enrich_lock:
                return self._enrich_gen != my_gen

        def _wait_polite(seconds: float) -> bool:
            """Sleep with instant wake-up if scan/enrichment/window is cancelled. Returns True if cancelled."""
            end_at = time.monotonic() + max(0.0, seconds)
            while time.monotonic() < end_at:
                if _is_cancelled():
                    return True
                my_stop.wait(timeout=min(0.25, max(0.05, end_at - time.monotonic())))
            return _is_cancelled()

        def _enrich_worker() -> None:
            pending = [it for it in items if not it.get("metadata_loaded")]
            if not pending:
                return

            # Account Safety Shield: sequential pacing + human jitter + 12-reel breathing pause + 429 circuit-breaker
            for idx, it in enumerate(pending, start=1):
                if _is_cancelled():
                    break
                try:
                    res = fetch_reel_metadata(
                        it["url"],
                        fields=fields,
                        cookies_browser=cookies_browser,
                        cookies_file=cookies_file,
                        fb_cookies_file=fb_cookies_file,
                    )
                except Exception:
                    continue
                if _is_cancelled():
                    break
                if res.get("rate_limited"):
                    warn_ev = json.dumps(
                        {
                            "project_id": project_id,
                            "message": "Account Safety Shield paused metadata fetching (rate-limit detected). Wait a few minutes before scanning more.",
                        },
                        ensure_ascii=False,
                    )
                    self._safe_eval_js(f"window.__onReelRateLimited && window.__onReelRateLimited({warn_ev});")
                    break
                if res.get("ok") and res.get("patch"):
                    updated = self.reels_projects.update_reel_item(project_id, it["id"], res["patch"])
                    if updated and not _is_cancelled():
                        ev = json.dumps(
                            {
                                "project_id": project_id,
                                "reel_id": it["id"],
                                "patch": res["patch"],
                                "item": updated,
                            },
                            ensure_ascii=False,
                        )
                        self._safe_eval_js(f"window.__onReelEnriched && window.__onReelEnriched({ev});")

                if idx < len(pending):
                    delay = random.uniform(7.5, 10.5) if (idx % 12 == 0) else random.uniform(1.8, 3.6)
                    if _wait_polite(delay):
                        break

        th = threading.Thread(target=_enrich_worker, daemon=True, name="reels-meta-enrich")
        with self._enrich_lock:
            self._enrich_thread = th
        th.start()

    def stop_fb_scan(self) -> dict[str, Any]:
        with self._fb_scan_lock:
            if self._fb_scan_stop is not None:
                self._fb_scan_stop.set()
        self._stop_background_enrichment()
        return {"ok": True}

    def fetch_reel_details(
        self,
        project_id: str,
        reel_id: str,
        url: str,
        fields: list[str] | None = None,
    ) -> dict[str, Any]:
        settings = self.storage.get_settings()
        res = fetch_reel_metadata(
            url,
            fields=fields or ["caption", "date", "likes", "comments"],
            cookies_browser=settings.get("cookies_browser", "none"),
            cookies_file=settings.get("cookies_file", ""),
            fb_cookies_file=settings.get("fb_cookies_file", ""),
        )
        if not res.get("ok"):
            return res
        updated = (
            self.reels_projects.update_reel_item(project_id, reel_id, res["patch"])
            if project_id
            else None
        )
        return {"ok": True, "patch": res["patch"], "item": updated}

    def get_reel_stream_url(self, reel_url: str) -> dict[str, Any]:
        """Resolve an in-app playable local HTTP range-proxy stream URL for a Reel."""
        settings = self.storage.get_settings()
        return self.reel_stream.get_stream_url(
            reel_url,
            cookies_browser=settings.get("cookies_browser", "none"),
            cookies_file=settings.get("cookies_file", ""),
            fb_cookies_file=settings.get("fb_cookies_file", ""),
        )

    def transcribe_single_reel(
        self,
        project_id: str,
        reel_id: str,
        url: str,
        model_name: str = "",
        language: str = "en",
    ) -> dict[str, Any]:
        settings = self.storage.get_settings()
        m = model_name or settings.get("whisper_model", "base")
        cpu_mode = settings.get("whisper_cpu_mode", "balanced")
        keep_audio = bool(settings.get("keep_whisper_audio", False))
        audio_dir = str(Path(settings.get("output_dir", "")) / "Audio_Cache") if keep_audio else None

        res = extract_reel_transcript(
            url,
            cookies_browser=settings.get("cookies_browser", "none"),
            cookies_file=settings.get("cookies_file", ""),
            fb_cookies_file=settings.get("fb_cookies_file", ""),
            use_whisper=True,
            model_name=m,
            language=language or "en",
            cpu_mode=cpu_mode,
            keep_audio=keep_audio,
            audio_cache_dir=audio_dir,
        )
        if res.get("ok"):
            patch = {
                "transcript": res.get("text", ""),
                "transcript_source": res.get("source", f"Whisper ({m})"),
                "transcript_segments": res.get("segments", []),
                "hook": res.get("hook", ""),
            }
            if project_id:
                self.reels_projects.update_reel_item(project_id, reel_id, patch)
        return res

    def save_reel_transcript(
        self,
        project_id: str,
        reel_id: str,
        transcript_text: str,
    ) -> dict[str, Any]:
        clean = str(transcript_text or "").strip()
        patch = {
            "transcript": clean,
            "transcript_source": "Edited",
            "hook": extract_hook_line(clean),
        }
        updated = self.reels_projects.update_reel_item(project_id, reel_id, patch) if project_id else None
        return {"ok": True, "item": updated, "patch": patch}

    def export_single_transcript_file(self, filename: str, content: str) -> dict[str, Any]:
        """Save a single Reel Studio .txt or .srt transcript directly into the user's save folder."""
        body = (content or "").strip()
        if not body:
            return {"ok": False, "error": "Transcript is empty."}
        out_dir = Path(self.storage.get_settings().get("output_dir") or "")
        out_dir.mkdir(parents=True, exist_ok=True)
        raw_name = (filename or "transcript.txt").strip()
        ext = ".srt" if raw_name.lower().endswith(".srt") else ".txt"
        stem = safe_filename(Path(raw_name).stem or "transcript", max_len=80)
        dest = out_dir / f"{stem}{ext}"
        dest.write_text(body + "\n", encoding="utf-8")
        return {"ok": True, "file_path": str(dest)}

    def start_fb_transcript_export(
        self,
        mode: str,
        page_name: str,
        page_url: str,
        items: list[dict[str, Any]],
        use_whisper: bool = True,
        project_id: str = "",
    ) -> dict[str, Any]:
        with self._fb_export_lock:
            if self._fb_export_thread and self._fb_export_thread.is_alive():
                return {"ok": False, "error": "Transcript export is already running."}
            cancel_ev = threading.Event()
            self._fb_export_cancel = cancel_ev

            settings = self.storage.get_settings()
            out_dir = settings.get("output_dir", "")
            cookies_browser = settings.get("cookies_browser", "none")
            cookies_file = settings.get("cookies_file", "")
            fb_cookies_file = settings.get("fb_cookies_file", "")
            model_name = settings.get("whisper_model", "base")
            cpu_mode = settings.get("whisper_cpu_mode", "balanced")

            def _emit_prog(payload: dict[str, Any]) -> None:
                data = json.dumps(payload, ensure_ascii=False)
                self._safe_eval_js(f"window.__onFbExportProgress && window.__onFbExportProgress({data});")

            def _runner() -> None:
                try:
                    fmt = str(mode).lower()
                    if fmt == "txt":
                        res = export_individual_transcripts_txt(
                            items=items,
                            output_dir=out_dir,
                            cookies_browser=cookies_browser,
                            cookies_file=cookies_file,
                            fb_cookies_file=fb_cookies_file,
                            use_whisper=bool(use_whisper),
                            model_name=model_name,
                            cpu_mode=cpu_mode,
                            cancel_event=cancel_ev,
                            on_progress=_emit_prog,
                        )
                    elif fmt == "csv":
                        res = export_ranked_csv(
                            page_name=page_name,
                            page_url=page_url,
                            items=items,
                            output_dir=out_dir,
                            cookies_browser=cookies_browser,
                            cookies_file=cookies_file,
                            fb_cookies_file=fb_cookies_file,
                            use_whisper=bool(use_whisper),
                            model_name=model_name,
                            cpu_mode=cpu_mode,
                            cancel_event=cancel_ev,
                            on_progress=_emit_prog,
                        )
                    else:
                        res = export_ranked_transcripts_md(
                            page_name=page_name,
                            page_url=page_url,
                            items=items,
                            output_dir=out_dir,
                            cookies_browser=cookies_browser,
                            cookies_file=cookies_file,
                            fb_cookies_file=fb_cookies_file,
                            use_whisper=bool(use_whisper),
                            model_name=model_name,
                            cpu_mode=cpu_mode,
                            cancel_event=cancel_ev,
                            on_progress=_emit_prog,
                        )
                except Exception as exc:
                    res = {"ok": False, "error": str(exc)}

                if res.get("ok") and project_id and isinstance(res.get("items"), list):
                    for enriched_it in res["items"]:
                        patch_obj: dict[str, Any] = {}
                        if enriched_it.get("transcript"):
                            patch_obj["transcript"] = enriched_it["transcript"]
                            patch_obj["transcript_source"] = enriched_it.get("transcript_source", "")
                            patch_obj["hook"] = enriched_it.get("hook", "")
                        if enriched_it.get("caption"):
                            patch_obj["caption"] = enriched_it["caption"]
                        if enriched_it.get("title"):
                            patch_obj["title"] = enriched_it["title"]
                        if enriched_it.get("posted_at"):
                            patch_obj["posted_at"] = enriched_it["posted_at"]
                        if enriched_it.get("likes") is not None:
                            patch_obj["likes"] = enriched_it["likes"]
                            if enriched_it.get("likes_text"):
                                patch_obj["likes_text"] = enriched_it["likes_text"]
                        if enriched_it.get("comments_count") is not None:
                            patch_obj["comments_count"] = enriched_it["comments_count"]
                        if patch_obj:
                            self.reels_projects.update_reel_item(
                                project_id,
                                str(enriched_it["id"]),
                                patch_obj,
                            )

                res["mode"] = str(mode).lower()
                payload = json.dumps(res, ensure_ascii=False)
                self._safe_eval_js(f"window.__onFbExportDone && window.__onFbExportDone({payload});")

            th = threading.Thread(target=_runner, daemon=True, name="fb-transcript-export")
            self._fb_export_thread = th
            th.start()
            return {"ok": True}

    def cancel_fb_transcript_export(self) -> dict[str, Any]:
        with self._fb_export_lock:
            if self._fb_export_cancel is not None:
                self._fb_export_cancel.set()
        return {"ok": True}

    def fetch_thumbnail_proxy(self, url: str) -> dict[str, Any]:
        data_url = fetch_thumbnail_data_url(url, timeout=6)
        return {"ok": bool(data_url), "data_url": data_url}

    def enqueue_download(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.queue.enqueue(payload)

    def enqueue_batch(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        added = []
        errors = []
        for item in items:
            res = self.queue.enqueue(item)
            if res.get("ok"):
                added.append(res["job"])
            else:
                errors.append(res.get("error", "Failed to queue item"))
        return {"ok": len(added) > 0, "added": added, "errors": errors}

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        return self.queue.cancel_job(job_id)

    def retry_job(self, job_id: str) -> dict[str, Any]:
        return self.queue.retry_job(job_id)

    def remove_job(self, job_id: str) -> dict[str, Any]:
        return self.queue.remove_job(job_id)

    def clear_completed_jobs(self) -> dict[str, Any]:
        return {"ok": True, "queue": self.queue.clear_completed()}

    def get_state(self) -> dict[str, Any]:
        return {
            "settings": self.storage.get_settings(),
            "queue": self.queue.list_jobs(),
            "history": self.storage.get_history(),
        }

    def _pick_folder_dialog(self, initial_dir: str) -> str | None:
        import webview  # type: ignore

        with self._window_lock:
            win = self._window
        if win is None or self._closing_event.is_set():
            return None

        start_dir = initial_dir if initial_dir and os.path.isdir(initial_dir) else str(Path.home())
        dialog_type = getattr(webview, "FOLDER_DIALOG", None)
        if dialog_type is None and hasattr(webview, "FileDialog"):
            dialog_type = webview.FileDialog.FOLDER

        result = win.create_file_dialog(dialog_type, directory=start_dir)
        if not result:
            return None
        return result[0] if isinstance(result, (list, tuple)) else str(result)

    def pick_output_folder(self) -> dict[str, Any]:
        with self._window_lock:
            win = self._window
        if win is None or self._closing_event.is_set():
            return {"ok": False, "error": "Window is not active."}

        current = self.storage.get_settings().get("output_dir") or str(Path.home() / "Downloads")
        chosen = self._pick_folder_dialog(current)
        if not chosen:
            return {"ok": False, "cancelled": True}

        Path(chosen).mkdir(parents=True, exist_ok=True)
        settings = self.storage.update_settings({"output_dir": chosen})
        return {"ok": True, "output_dir": chosen, "settings": settings}

    def pick_studio_folder(self) -> dict[str, Any]:
        with self._window_lock:
            win = self._window
        if win is None or self._closing_event.is_set():
            return {"ok": False, "error": "Window is not active."}

        current = self.storage.get_settings().get("studio_root") or str(Path.home() / "Desktop")
        chosen = self._pick_folder_dialog(current)
        if not chosen:
            return {"ok": False, "cancelled": True}

        settings = self.storage.update_settings({"studio_root": chosen})
        return {"ok": True, "studio_root": chosen, "settings": settings}

    def open_folder(self, target_path: str = "") -> dict[str, Any]:
        path = (target_path or "").strip() or self.storage.get_settings().get("output_dir", "")
        if not path:
            return {"ok": False, "error": "No path specified."}
        norm = os.path.normpath(path)
        try:
            if os.path.isfile(norm):
                subprocess.Popen(["explorer", "/select,", norm])
                return {"ok": True}
            folder = norm if os.path.isdir(norm) else os.path.dirname(norm)
            if folder and os.path.isdir(folder):
                os.startfile(folder)
                return {"ok": True}
            return {"ok": False, "error": f"Folder not found: {norm}"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def open_file(self, file_path: str) -> dict[str, Any]:
        norm = os.path.normpath((file_path or "").strip())
        if not norm or not os.path.isfile(norm):
            return {"ok": False, "error": "File does not exist on disk."}
        blocked_exts = {
            ".exe", ".bat", ".cmd", ".ps1", ".psm1", ".vbs", ".vbe",
            ".js", ".jse", ".wsf", ".wsh", ".msi", ".msp", ".scr",
            ".hta", ".com", ".pif", ".reg", ".cpl", ".lnk",
        }
        ext = os.path.splitext(norm)[1].lower()
        if ext in blocked_exts:
            return {"ok": False, "error": f"Refusing to open executable file type: {ext}"}
        try:
            os.startfile(norm)
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def get_history(self) -> list[dict[str, Any]]:
        return self.storage.get_history()

    def delete_history_item(self, item_id: str) -> dict[str, Any]:
        return {"ok": True, "history": self.storage.delete_history_item(item_id)}

    def clear_history(self) -> dict[str, Any]:
        return {"ok": True, "history": self.storage.clear_history()}

    def list_studio_projects(self) -> dict[str, Any]:
        studio_root = self.storage.get_settings().get("studio_root", "")
        return list_studio_projects(studio_root)

    def send_to_studio(
        self,
        file_path: str,
        project_path: str,
        target_subdir: str = "auto",
        history_id: str | None = None,
    ) -> dict[str, Any]:
        studio_root = self.storage.get_settings().get("studio_root", "")
        res = send_file_to_project(file_path, project_path, target_subdir=target_subdir, studio_root=studio_root)
        if res.get("ok") and history_id:
            self.storage.mark_sent_to_studio(history_id, res["dest_path"], res["project_name"])
        return res

    def get_setting(self, key: str, default: Any = None) -> Any:
        settings = self.storage.get_settings()
        return settings.get(key, default)

    def save_setting(self, key: str, value: Any) -> dict[str, Any]:
        if not key:
            return {"ok": False, "error": "Missing setting key"}
        return self.update_settings({str(key): value})

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        settings = self.storage.update_settings(patch or {})
        self.queue.set_max_concurrent(settings.get("max_concurrent", 2))
        if patch and any(
            k in patch for k in ("cookies_browser", "cookies_file", "fb_cookies_file", "ig_cookies_file")
        ):
            clear_analyze_cache()
        return {"ok": True, "settings": settings}

    def read_clipboard_links(self) -> dict[str, Any]:
        raw = read_windows_clipboard_text()
        urls = extract_urls_from_text(raw)
        signature = (
            hashlib.sha256("\n".join(urls).encode("utf-8")).hexdigest()[:16]
            if urls
            else ""
        )
        return {
            "ok": True,
            "urls": urls,
            "raw_present": bool(raw.strip()),
            "signature": signature,
        }

    def minimize_window(self) -> dict[str, Any]:
        with self._window_lock:
            win = self._window
        if win is None or self._closing_event.is_set():
            return {"ok": False, "error": "Window is not active."}
        try:
            win.minimize()
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def toggle_maximize_window(self) -> dict[str, Any]:
        with self._window_lock:
            win = self._window
        if win is None or self._closing_event.is_set():
            return {"ok": False, "error": "Window is not active."}
        try:
            is_max = self._is_maximized
            try:
                from webview.platforms.winforms import BrowserView  # type: ignore
                import System.Windows.Forms as WinForms  # type: ignore

                browser = BrowserView.instances.get(win.uid)
                if browser is not None and not getattr(browser, "IsDisposed", False) and getattr(browser, "IsHandleCreated", False):
                    is_max = browser.WindowState == WinForms.FormWindowState.Maximized
                    if not is_max:
                        def _prep_bounds() -> None:
                            try:
                                if not getattr(browser, "IsDisposed", False):
                                    browser.MaximizedBounds = WinForms.Screen.FromControl(browser).WorkingArea
                            except Exception:
                                pass

                        import System  # type: ignore

                        browser.Invoke(System.Action(_prep_bounds))
            except Exception:
                pass

            if is_max:
                win.restore()
                self._is_maximized = False
            else:
                win.maximize()
                self._is_maximized = True
            return {"ok": True, "maximized": self._is_maximized}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def close_window(self) -> dict[str, Any]:
        self._teardown_resources()
        with self._window_lock:
            win = self._window
        if win is None:
            return {"ok": True}
        try:
            win.destroy()
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}


def _detect_windows_prefers_dark() -> bool:
    """Read Windows Personalize registry flag so startup background matches System mode."""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return int(val) == 0
    except Exception:
        return False


def create_ui_app(storage: StorageManager) -> Any:
    """Create lightweight Bottle app serving ui/ plus dynamic zero-FOUC theme-init.js."""
    import bottle  # type: ignore

    ui_dir = str(UI_INDEX.parent)
    server_app = bottle.Bottle()
    thumb_token = secrets.token_urlsafe(18)
    csp_policy = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob: https:; "
        "media-src 'self' blob: http://127.0.0.1:*; "
        "connect-src 'self' http://127.0.0.1:*; "
        "font-src 'self' data:; "
        "object-src 'none'; "
        "base-uri 'self'; "
        "frame-ancestors 'none'"
    )

    @server_app.get("/theme-init.js")
    def _theme_init_js() -> str:
        cur_settings = storage.get_settings()
        mode = str(cur_settings.get("theme", "system") or "system").strip().lower()
        if mode not in ("light", "dark", "system"):
            mode = "system"
        grad_mode = str(cur_settings.get("gradient_mode", "animated") or "animated").strip().lower()
        if grad_mode not in ("animated", "static", "off"):
            grad_mode = "animated"
        bottle.response.content_type = "application/javascript; charset=utf-8"
        bottle.response.set_header("Cache-Control", "no-cache, no-store, must-revalidate")
        return (
            f"window.__AIPY_THEME_MODE__ = {json.dumps(mode)};"
            f"window.__AIPY_GRADIENT_MODE__ = {json.dumps(grad_mode)};"
            f"window.__AIPY_THUMB_TOKEN__ = {json.dumps(thumb_token)};"
        )

    @server_app.get("/thumb-proxy")
    def _thumb_proxy():
        import urllib.error
        import urllib.parse
        import urllib.request

        req_tok = str(bottle.request.query.get("token") or "")
        if not req_tok or not secrets.compare_digest(req_tok, thumb_token):
            bottle.abort(403, "Invalid token")
        raw_url = str(bottle.request.query.get("url") or "").strip()
        if not raw_url:
            bottle.abort(400, "Missing url")
        allowed = ("cdninstagram.com", "fbcdn.net", "instagram.com", "fbsbx.com")

        def _is_allowed_cdn(target_url: str) -> bool:
            p = urllib.parse.urlparse(target_url)
            h = (p.hostname or "").lower()
            return p.scheme == "https" and any(h == d or h.endswith(f".{d}") for d in allowed)

        if not _is_allowed_cdn(raw_url):
            bottle.abort(403, "Forbidden")

        class _CdnRedirectHandler(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                if not _is_allowed_cdn(newurl):
                    raise urllib.error.HTTPError(newurl, 403, "Forbidden redirect", headers, fp)
                return super().redirect_request(req, fp, code, msg, headers, newurl)

        max_bytes = 5 * 1024 * 1024
        req = urllib.request.Request(
            raw_url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                "Referer": "https://www.instagram.com/",
            },
        )
        try:
            opener = urllib.request.build_opener(_CdnRedirectHandler())
            with opener.open(req, timeout=10) as resp:
                data = resp.read(max_bytes + 1)
                if len(data) > max_bytes:
                    bottle.abort(413, "Thumbnail too large")
                ctype = (resp.headers.get("Content-Type") or "image/jpeg").split(";")[0].strip().lower()
                if not ctype.startswith("image/"):
                    bottle.abort(415, "Unsupported content type")
            bottle.response.content_type = ctype
            bottle.response.set_header("Cache-Control", "public, max-age=3600")
            return data
        except bottle.HTTPError:
            raise
        except Exception:
            bottle.abort(502, "Failed")

    @server_app.get("/")
    def _index_file():
        res = bottle.static_file("index.html", root=ui_dir)
        res.set_header("Cache-Control", "no-cache, no-store, must-revalidate")
        res.set_header("Content-Security-Policy", csp_policy)
        res.set_header("X-Content-Type-Options", "nosniff")
        return res

    @server_app.get("/<filename:path>")
    def _static_asset(filename: str):
        bottle.response.set_header("Cache-Control", "no-cache, no-store, must-revalidate")
        return bottle.static_file(filename, root=ui_dir)

    return server_app


def main() -> int:
    # Ensure pywebview and yt-dlp are installed when running from source
    if not getattr(sys, "frozen", False):
        env = check_environment()
        if not env["pywebview"]["installed"] or not env["yt_dlp"]["installed"]:
            print("Installing missing Python dependencies...")
            res = install_missing_packages()
            if not res["ok"]:
                print(f"Environment setup failed: {res['message']}", file=sys.stderr)
                return 1

    # Pre-warm yt_dlp on main thread before PyWebView RPC threads start (prevents cold delay & import lock deadlock)
    try:
        _get_ytdlp()
    except Exception:
        pass

    import webview  # type: ignore

    api = GrabberApi()
    initial_theme = str(api.get_setting("theme", "system") or "system").lower()
    if initial_theme not in ("light", "dark", "system"):
        initial_theme = "system"
    effective_dark = initial_theme == "dark" or (
        initial_theme == "system" and _detect_windows_prefers_dark()
    )
    startup_bg = "#0F1115" if effective_dark else "#F7F8FA"
    ui_app = create_ui_app(api.storage)

    window = webview.create_window(
        title="AIPY Media Grabber",
        url=ui_app,
        js_api=api,
        width=1180,
        height=790,
        min_size=(760, 580),
        resizable=True,
        frameless=True,
        easy_drag=False,
        shadow=True,
        background_color=startup_bg,
        text_select=True,
    )
    api.attach_window(window)

    debug_mode = "--debug" in sys.argv
    icon_arg = str(APP_ICON) if APP_ICON.is_file() else None
    webview.start(
        gui="edgechromium",
        debug=debug_mode,
        icon=icon_arg,
        private_mode=False,
        storage_path=str(get_webview_storage_dir()),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
