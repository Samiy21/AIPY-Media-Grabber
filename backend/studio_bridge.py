"""Bridge for copying downloaded media into AIPY Video Studio projects."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v"}
AUDIO_EXTS = {".mp3", ".m4a", ".wav", ".aac", ".ogg", ".flac", ".opus"}
SUB_EXTS = {".srt", ".vtt", ".txt", ".ass"}


def infer_asset_subdir(file_path: str | Path) -> str:
    """Choose the best AIPY Video Studio assets subfolder based on file extension."""
    ext = Path(file_path).suffix.lower()
    if ext in AUDIO_EXTS:
        return "assets/audio"
    if ext in SUB_EXTS:
        return "assets/subtitles"
    return "assets/backgrounds"


def list_studio_projects(studio_root: str | Path) -> dict[str, Any]:
    """List available projects from projects_registry.json and projects/ folder."""
    root = Path(studio_root)
    if not root.exists():
        return {"ok": False, "studio_root": str(root), "projects": [], "error": "AIPY Video Studio folder not found."}

    projects_by_path: dict[str, dict[str, Any]] = {}
    registry_path = root / "projects_registry.json"
    if registry_path.is_file():
        try:
            data = json.loads(registry_path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                for entry in data:
                    p = entry.get("path")
                    if p and os.path.isdir(p) and not entry.get("archived", False):
                        norm = str(Path(p))
                        projects_by_path[norm.lower()] = {
                            "path": norm,
                            "name": entry.get("name") or Path(p).name,
                            "width": entry.get("width", 1080),
                            "height": entry.get("height", 1920),
                            "fps": entry.get("fps", 60),
                            "last_edited": entry.get("last_edited", ""),
                        }
        except Exception:
            pass

    projects_dir = root / "projects"
    if projects_dir.is_dir():
        for child in projects_dir.iterdir():
            if child.is_dir():
                norm = str(child)
                key = norm.lower()
                if key not in projects_by_path:
                    projects_by_path[key] = {
                        "path": norm,
                        "name": child.name,
                        "width": 1080,
                        "height": 1920,
                        "fps": 60,
                        "last_edited": "",
                    }

    projects = list(projects_by_path.values())
    projects.sort(key=lambda item: item.get("last_edited", ""), reverse=True)
    return {"ok": True, "studio_root": str(root), "projects": projects}


def send_file_to_project(
    source_path: str | Path,
    project_path: str | Path,
    target_subdir: str | None = None,
    studio_root: str | Path | None = None,
) -> dict[str, Any]:
    """Copy a downloaded file into an AIPY Video Studio project's assets directory."""
    src = Path(source_path).resolve()
    if not src.is_file():
        return {"ok": False, "error": f"Source file not found: {src}"}

    proj = Path(project_path).resolve()
    if not proj.is_dir():
        return {"ok": False, "error": f"Target project folder not found: {proj}"}

    if studio_root:
        root_resolved = Path(studio_root).resolve()
        try:
            if not proj.is_relative_to(root_resolved):
                return {"ok": False, "error": "Target project must be inside the configured Studio root."}
        except Exception:
            return {"ok": False, "error": "Invalid target project path."}

    allowed_subdirs = {
        "auto": infer_asset_subdir(src),
        "backgrounds": "assets/backgrounds",
        "audio": "assets/audio",
        "subtitles": "assets/subtitles",
        "imports": "assets/imports",
    }
    rel_subdir = allowed_subdirs.get((target_subdir or "auto").strip().lower(), infer_asset_subdir(src))
    dest_dir = proj / rel_subdir
    dest_dir.mkdir(parents=True, exist_ok=True)

    dest = dest_dir / src.name
    if dest.exists():
        stem, suffix = src.stem, src.suffix
        counter = 1
        while dest.exists():
            dest = dest_dir / f"{stem}_{counter}{suffix}"
            counter += 1

    shutil.copy2(src, dest)
    return {
        "ok": True,
        "dest_path": str(dest),
        "project_name": proj.name,
        "subdir": rel_subdir,
    }
