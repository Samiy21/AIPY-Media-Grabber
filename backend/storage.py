"""Persistent JSON storage for settings and download history."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from backend.ig_session import SUPPORTED_COOKIE_BROWSERS, get_app_data_dir

BASE_DIR = Path(__file__).resolve().parent.parent


def _default_data_file() -> Path:
    """Persist settings/history in %LOCALAPPDATA% when packaged as an .exe."""
    return get_app_data_dir() / "state.json"


DEFAULT_DATA_FILE = _default_data_file()
DEFAULT_STUDIO_ROOT = str(Path.home() / "Desktop" / "AIPY-Video-Studio")

ALLOWED_THEMES = ("light", "dark", "system")
ALLOWED_GRADIENT_MODES = ("animated", "static", "off")
ALLOWED_WHISPER_MODELS = ("tiny", "base", "small")
ALLOWED_WHISPER_CPU_MODES = ("low", "balanced", "max")

ALLOWED_DEFAULT_FORMATS = (
    "video_best",
    "video_2160",
    "video_1440",
    "video_1080",
    "video_720",
    "video_480",
    "video_360",
    "audio_mp3",
    "audio_m4a",
    "audio_wav",
)


def default_output_dir() -> str:
    """Return default user downloads folder for AIPY Media Grabber."""
    return str(Path.home() / "Downloads" / "AIPY-Media-Grabber")


DEFAULT_SETTINGS: dict[str, Any] = {
    "output_dir": default_output_dir(),
    "cookies_browser": "none",
    "cookies_file": "",
    "fb_cookies_file": "",
    "ig_cookies_file": "",
    "max_concurrent": 2,
    "studio_root": DEFAULT_STUDIO_ROOT,
    "default_format": "video_1080",
    "clipboard_autodetect": True,
    "auto_download_on_paste": True,
    "theme": "system",
    "gradient_mode": "animated",
    "whisper_model": "base",
    "whisper_cpu_mode": "balanced",
    "keep_whisper_audio": False,
}


class StorageManager:
    """Thread-safe JSON persistence anchored to script base path."""

    def __init__(self, data_file: str | Path | None = None) -> None:
        self.data_file = Path(data_file) if data_file else DEFAULT_DATA_FILE
        self._lock = threading.Lock()
        self._state = self._load_or_init()

    def _default_state(self) -> dict[str, Any]:
        settings = dict(DEFAULT_SETTINGS)
        settings["output_dir"] = default_output_dir()
        return {
            "settings": settings,
            "history": [],
        }

    def _load_or_init(self) -> dict[str, Any]:
        default = self._default_state()
        if not self.data_file.exists():
            self._write_atomic(default)
            return default
        try:
            loaded = json.loads(self.data_file.read_text(encoding="utf-8"))
            settings = dict(default["settings"])
            settings.update(loaded.get("settings") or {})
            if settings.get("default_format") not in ALLOWED_DEFAULT_FORMATS:
                settings["default_format"] = DEFAULT_SETTINGS["default_format"]
            if settings.get("cookies_browser") not in SUPPORTED_COOKIE_BROWSERS:
                settings["cookies_browser"] = DEFAULT_SETTINGS["cookies_browser"]
            if not isinstance(settings.get("cookies_file"), str):
                settings["cookies_file"] = ""
            if not isinstance(settings.get("fb_cookies_file"), str):
                settings["fb_cookies_file"] = ""
            if not isinstance(settings.get("ig_cookies_file"), str):
                settings["ig_cookies_file"] = ""
            if not isinstance(settings.get("clipboard_autodetect"), bool):
                settings["clipboard_autodetect"] = DEFAULT_SETTINGS["clipboard_autodetect"]
            if not isinstance(settings.get("auto_download_on_paste"), bool):
                settings["auto_download_on_paste"] = DEFAULT_SETTINGS["auto_download_on_paste"]
            if settings.get("theme") not in ALLOWED_THEMES:
                settings["theme"] = DEFAULT_SETTINGS["theme"]
            if settings.get("gradient_mode") not in ALLOWED_GRADIENT_MODES:
                settings["gradient_mode"] = DEFAULT_SETTINGS["gradient_mode"]
            if settings.get("whisper_model") not in ALLOWED_WHISPER_MODELS:
                settings["whisper_model"] = DEFAULT_SETTINGS["whisper_model"]
            if settings.get("whisper_cpu_mode") not in ALLOWED_WHISPER_CPU_MODES:
                settings["whisper_cpu_mode"] = DEFAULT_SETTINGS["whisper_cpu_mode"]
            if not isinstance(settings.get("keep_whisper_audio"), bool):
                settings["keep_whisper_audio"] = DEFAULT_SETTINGS["keep_whisper_audio"]
            history = list(loaded.get("history") or [])
            return {"settings": settings, "history": history}
        except Exception:
            return default

    def _write_atomic(self, state: dict[str, Any]) -> None:
        self.data_file.parent.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(state, indent=2, ensure_ascii=False)
        fd, tmp_name = tempfile.mkstemp(prefix=".state_", suffix=".tmp", dir=str(self.data_file.parent))
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(raw)
            last_err: Exception | None = None
            for attempt in range(5):
                try:
                    os.replace(tmp, self.data_file)
                    return
                except PermissionError as exc:
                    last_err = exc
                    time.sleep(0.05 * (attempt + 1))
            if last_err is not None:
                raise last_err
        finally:
            try:
                if tmp.exists():
                    tmp.unlink(missing_ok=True)
            except Exception:
                pass

    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state["settings"])

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            settings = self._state["settings"]
            if "output_dir" in patch and patch["output_dir"]:
                settings["output_dir"] = str(Path(patch["output_dir"]))
            if "cookies_browser" in patch and patch["cookies_browser"] in SUPPORTED_COOKIE_BROWSERS:
                settings["cookies_browser"] = patch["cookies_browser"]
            if "cookies_file" in patch and isinstance(patch["cookies_file"], str):
                settings["cookies_file"] = patch["cookies_file"].strip()
            if "fb_cookies_file" in patch and isinstance(patch["fb_cookies_file"], str):
                settings["fb_cookies_file"] = patch["fb_cookies_file"].strip()
            if "ig_cookies_file" in patch and isinstance(patch["ig_cookies_file"], str):
                settings["ig_cookies_file"] = patch["ig_cookies_file"].strip()
            if "max_concurrent" in patch:
                try:
                    val = int(patch["max_concurrent"])
                    settings["max_concurrent"] = max(1, min(3, val))
                except (TypeError, ValueError):
                    pass
            if "studio_root" in patch and patch["studio_root"]:
                settings["studio_root"] = str(patch["studio_root"]).strip()
            if "default_format" in patch and patch["default_format"] in ALLOWED_DEFAULT_FORMATS:
                settings["default_format"] = patch["default_format"]
            if "clipboard_autodetect" in patch:
                val = patch["clipboard_autodetect"]
                if isinstance(val, bool):
                    settings["clipboard_autodetect"] = val
                elif isinstance(val, str) and val.strip().lower() in ("true", "false"):
                    settings["clipboard_autodetect"] = val.strip().lower() == "true"
            if "auto_download_on_paste" in patch:
                val = patch["auto_download_on_paste"]
                if isinstance(val, bool):
                    settings["auto_download_on_paste"] = val
                elif isinstance(val, str) and val.strip().lower() in ("true", "false"):
                    settings["auto_download_on_paste"] = val.strip().lower() == "true"
            if "theme" in patch and isinstance(patch["theme"], str):
                theme_val = patch["theme"].strip().lower()
                if theme_val in ALLOWED_THEMES:
                    settings["theme"] = theme_val
            if "gradient_mode" in patch and isinstance(patch["gradient_mode"], str):
                grad_val = patch["gradient_mode"].strip().lower()
                if grad_val in ALLOWED_GRADIENT_MODES:
                    settings["gradient_mode"] = grad_val
            if "whisper_model" in patch and isinstance(patch["whisper_model"], str):
                wm = patch["whisper_model"].strip().lower()
                if wm in ALLOWED_WHISPER_MODELS:
                    settings["whisper_model"] = wm
            if "whisper_cpu_mode" in patch and isinstance(patch["whisper_cpu_mode"], str):
                wcm = patch["whisper_cpu_mode"].strip().lower()
                if wcm in ALLOWED_WHISPER_CPU_MODES:
                    settings["whisper_cpu_mode"] = wcm
            if "keep_whisper_audio" in patch:
                val = patch["keep_whisper_audio"]
                if isinstance(val, bool):
                    settings["keep_whisper_audio"] = val
                elif isinstance(val, str) and val.strip().lower() in ("true", "false"):
                    settings["keep_whisper_audio"] = val.strip().lower() == "true"
            self._write_atomic(self._state)
            return dict(settings)

    @staticmethod
    def _annotate_history_item(item: dict[str, Any]) -> dict[str, Any]:
        out = dict(item)
        fp = str(out.get("file_path") or "").strip()
        out["file_exists"] = bool(fp and os.path.isfile(fp))
        return out

    def get_history(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._annotate_history_item(item) for item in self._state["history"]]

    def add_history_item(self, item: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            history = self._state["history"]
            clean = dict(item)
            clean.pop("file_exists", None)
            history.insert(0, clean)
            if len(history) > 500:
                del history[500:]
            self._write_atomic(self._state)
            return self._annotate_history_item(clean)

    def mark_sent_to_studio(self, item_id: str, dest_path: str, project_name: str) -> None:
        with self._lock:
            for item in self._state["history"]:
                if item.get("id") == item_id:
                    item["sent_to_studio"] = {
                        "dest_path": dest_path,
                        "project_name": project_name,
                    }
                    self._write_atomic(self._state)
                    break

    def delete_history_item(self, item_id: str) -> list[dict[str, Any]]:
        with self._lock:
            self._state["history"] = [
                item for item in self._state["history"] if item.get("id") != item_id
            ]
            self._write_atomic(self._state)
            return [self._annotate_history_item(item) for item in self._state["history"]]

    def clear_history(self) -> list[dict[str, Any]]:
        with self._lock:
            self._state["history"] = []
            self._write_atomic(self._state)
            return []
