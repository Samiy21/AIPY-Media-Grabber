"""Environment checks, dependency installer, and yt-dlp updater."""

from __future__ import annotations

import importlib
import importlib.metadata
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any


def _popen_hidden_kwargs() -> dict[str, Any]:
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def find_ffmpeg() -> tuple[str | None, str | None]:
    """Locate ffmpeg executable and read its version string."""
    candidates: list[str] = []

    exe_name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    bundled_roots: list[Path] = []
    if hasattr(sys, "_MEIPASS"):
        bundled_roots.append(Path(sys._MEIPASS))  # type: ignore[attr-defined]
    if getattr(sys, "frozen", False):
        bundled_roots.append(Path(sys.executable).resolve().parent)

    for root in bundled_roots:
        for rel in (Path("ffmpeg") / exe_name, Path(exe_name)):
            candidate = str(root / rel)
            if candidate not in candidates and os.path.isfile(candidate):
                candidates.append(candidate)

    project_root = Path(__file__).resolve().parent.parent
    for rel in (Path("vendor") / "ffmpeg" / exe_name, Path("ffmpeg") / exe_name):
        candidate = str(project_root / rel)
        if candidate not in candidates and os.path.isfile(candidate):
            candidates.append(candidate)

    which_ffmpeg = shutil.which("ffmpeg")
    if which_ffmpeg and which_ffmpeg not in candidates:
        candidates.append(which_ffmpeg)

    common_paths = [
        r"C:\ffmpeg\bin\ffmpeg.exe",
        str(Path.home() / "AppData" / "Local" / "Microsoft" / "WinGet" / "Links" / "ffmpeg.exe"),
        r"C:\Program Files\ffmpeg\bin\ffmpeg.exe",
    ]
    for path in common_paths:
        if path not in candidates and os.path.isfile(path):
            candidates.append(path)

    for exe in candidates:
        try:
            proc = subprocess.run(
                [exe, "-version"],
                capture_output=True,
                text=True,
                timeout=5,
                **_popen_hidden_kwargs(),
            )
            if proc.returncode == 0 and proc.stdout:
                first_line = proc.stdout.splitlines()[0].strip()
                version = first_line.replace("ffmpeg version", "").strip().split(" ")[0]
                return exe, version
        except Exception:
            continue
    return None, None


def find_ffprobe(ffmpeg_path: str | None = None) -> str | None:
    """Locate ffprobe executable near ffmpeg or on PATH."""
    which_probe = shutil.which("ffprobe")
    if which_probe:
        return which_probe
    if ffmpeg_path:
        sibling = str(Path(ffmpeg_path).with_name("ffprobe.exe" if os.name == "nt" else "ffprobe"))
        if os.path.isfile(sibling):
            return sibling
    return None


def _package_status(import_name: str, dist_name: str) -> dict[str, Any]:
    spec = importlib.util.find_spec(import_name)
    if spec is None:
        return {"installed": False, "version": None}
    version = None
    try:
        version = importlib.metadata.version(dist_name)
    except Exception:
        try:
            mod = importlib.import_module(import_name)
            version = getattr(mod, "__version__", None)
            if version is None and hasattr(mod, "version"):
                version = getattr(mod.version, "__version__", None)
        except Exception:
            version = "installed"
    return {"installed": True, "version": version or "installed"}


def check_environment() -> dict[str, Any]:
    """Check Python, PyWebView, yt-dlp, and FFmpeg status."""
    pywebview_info = _package_status("webview", "pywebview")
    ytdlp_info = _package_status("yt_dlp", "yt-dlp")
    ffmpeg_path, ffmpeg_version = find_ffmpeg()
    ffprobe_path = find_ffprobe(ffmpeg_path)

    all_ok = bool(pywebview_info["installed"] and ytdlp_info["installed"] and ffmpeg_path)
    return {
        "python_version": platform.python_version(),
        "python_executable": sys.executable,
        "pywebview": pywebview_info,
        "yt_dlp": ytdlp_info,
        "ffmpeg": {
            "installed": bool(ffmpeg_path),
            "path": ffmpeg_path,
            "ffprobe_path": ffprobe_path,
            "version": ffmpeg_version,
        },
        "all_ok": all_ok,
    }


def install_missing_packages() -> dict[str, Any]:
    """Install missing Python packages (pywebview, yt-dlp) using pip."""
    status = check_environment()
    if getattr(sys, "frozen", False):
        return {
            "ok": True,
            "installed": [],
            "message": "Running standalone executable; dependencies are already bundled.",
            "environment": status,
        }

    missing: list[str] = []
    if not status["pywebview"]["installed"]:
        missing.append("pywebview")
    if not status["yt_dlp"]["installed"]:
        missing.append("yt-dlp")

    if not missing:
        return {
            "ok": True,
            "installed": [],
            "message": "All required Python packages are already installed.",
            "environment": status,
        }

    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pip", "install", *missing],
            capture_output=True,
            text=True,
            timeout=180,
            **_popen_hidden_kwargs(),
        )
        ok = proc.returncode == 0
        updated = check_environment()
        return {
            "ok": ok,
            "installed": missing if ok else [],
            "message": (
                f"Installed: {', '.join(missing)}"
                if ok
                else (proc.stderr.strip() or proc.stdout.strip() or "pip install failed")
            ),
            "environment": updated,
        }
    except Exception as exc:
        return {
            "ok": False,
            "installed": [],
            "message": str(exc),
            "environment": check_environment(),
        }


def update_ytdlp() -> dict[str, Any]:
    """Update yt-dlp via pip and refresh version metadata."""
    before = check_environment()["yt_dlp"].get("version") or "unknown"
    if getattr(sys, "frozen", False):
        return {
            "ok": False,
            "old_version": before,
            "new_version": before,
            "message": (
                "Standalone .exe uses bundled yt-dlp. Download the latest release from GitHub to update."
            ),
            "environment": check_environment(),
        }
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pip", "install", "-U", "yt-dlp"],
            capture_output=True,
            text=True,
            timeout=180,
            **_popen_hidden_kwargs(),
        )
        if proc.returncode != 0:
            err = proc.stderr.strip() or proc.stdout.strip() or "Failed to update yt-dlp"
            return {
                "ok": False,
                "old_version": before,
                "new_version": before,
                "message": err,
                "environment": check_environment(),
            }

        try:
            import yt_dlp.version  # type: ignore

            importlib.reload(yt_dlp.version)
            import yt_dlp  # type: ignore

            importlib.reload(yt_dlp)
        except Exception:
            pass

        env = check_environment()
        after = env["yt_dlp"].get("version") or before
        changed = after != before
        msg = (
            f"Updated yt-dlp: {before} -> {after}"
            if changed
            else f"yt-dlp is already up to date ({after})"
        )
        return {
            "ok": True,
            "old_version": before,
            "new_version": after,
            "changed": changed,
            "message": msg,
            "environment": env,
        }
    except Exception as exc:
        return {
            "ok": False,
            "old_version": before,
            "new_version": before,
            "message": str(exc),
            "environment": check_environment(),
        }
