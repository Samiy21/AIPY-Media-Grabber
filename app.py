"""AIPY Media Grabber — PyWebView Desktop Application Entrypoint."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from backend.analyzer import analyze_url, clear_analyze_cache, _get_ytdlp
from backend.downloader import QueueManager
from backend.env_check import check_environment, install_missing_packages, update_ytdlp
from backend.ig_session import (
    clear_ig_session,
    get_ig_session_status,
    get_webview_storage_dir,
    write_netscape_cookies,
)
from backend.storage import StorageManager
from backend.studio_bridge import list_studio_projects, send_file_to_project
from backend.utils import extract_urls_from_text, fetch_thumbnail_data_url, read_windows_clipboard_text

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
        self._window: Any = None
        self._window_lock = threading.Lock()
        self._ig_login_window: Any = None
        self._ig_login_lock = threading.Lock()
        self._closing_event = threading.Event()
        self._is_maximized = False
        self.queue = QueueManager(self.storage, on_update=self._on_job_update)

    def attach_window(self, window: Any) -> None:
        with self._window_lock:
            self._window = window
        window.events.closing += self._on_window_closing
        window.events.closed += self._on_window_closed

    def _on_window_closing(self) -> None:
        self._closing_event.set()
        with self._ig_login_lock:
            ig_win = self._ig_login_window
            self._ig_login_window = None
        if ig_win is not None:
            try:
                ig_win.destroy()
            except Exception:
                pass
        self.queue.shutdown()

    def _on_window_closed(self) -> None:
        self._closing_event.set()
        with self._window_lock:
            self._window = None
        self.queue.shutdown()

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
        settings = self.storage.get_settings()
        return {
            "environment": check_environment(),
            "settings": settings,
            "queue": self.queue.list_jobs(),
            "history": self.storage.get_history(),
            "studio": list_studio_projects(settings.get("studio_root", "")),
            "instagram_session": get_ig_session_status(),
        }

    def check_environment(self) -> dict[str, Any]:
        return check_environment()

    def install_missing_packages(self) -> dict[str, Any]:
        return install_missing_packages()

    def update_ytdlp(self) -> dict[str, Any]:
        return update_ytdlp()

    def analyze_url(
        self,
        url: str,
        cookies_browser: str = "none",
        cookies_file: str = "",
    ) -> dict[str, Any]:
        effective_file = cookies_file or self.storage.get_settings().get("cookies_file", "")
        return analyze_url(url, cookies_browser, cookies_file=effective_file)

    def get_instagram_session(self) -> dict[str, Any]:
        return get_ig_session_status()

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
            if browser is None:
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

            browser.Invoke(System.Action(_wipe))
        except Exception:
            pass

    def disconnect_instagram(self) -> dict[str, Any]:
        status = clear_ig_session()
        self._clear_webview_instagram_cookies()
        clear_analyze_cache()
        self._emit_ig_session_update(status)
        return {"ok": True, "instagram_session": status}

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
        res = send_file_to_project(file_path, project_path, target_subdir=target_subdir)
        if res.get("ok") and history_id:
            self.storage.mark_sent_to_studio(history_id, res["dest_path"], res["project_name"])
        return res

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        settings = self.storage.update_settings(patch or {})
        self.queue.set_max_concurrent(settings.get("max_concurrent", 2))
        if patch and ("cookies_browser" in patch or "cookies_file" in patch):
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
                if browser is not None:
                    is_max = browser.WindowState == WinForms.FormWindowState.Maximized
                    if not is_max:
                        def _prep_bounds() -> None:
                            try:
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
        self._closing_event.set()
        self.queue.shutdown()
        with self._window_lock:
            win = self._window
        if win is None:
            return {"ok": True}
        try:
            win.destroy()
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}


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
    window = webview.create_window(
        title="AIPY Media Grabber",
        url=str(UI_INDEX),
        js_api=api,
        width=1180,
        height=790,
        min_size=(760, 580),
        resizable=True,
        frameless=True,
        easy_drag=False,
        shadow=True,
        background_color="#141415",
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
