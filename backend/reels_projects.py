"""Persistent project storage for scanned Facebook & Instagram Reels pages."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from backend.ig_session import get_app_data_dir


class ReelsProjectStore:
    """Thread-safe JSON persistence for scanned Page projects, metadata, and edited transcripts."""

    def __init__(self, root_dir: str | Path | None = None) -> None:
        self.root_dir = Path(root_dir) if root_dir else (get_app_data_dir() / "reels_projects")
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self.index_file = self.root_dir / "index.json"
        self._lock = threading.Lock()
        self._index = self._load_index()

    def _load_index(self) -> dict[str, Any]:
        default = {"last_active_id": "", "projects": []}
        if not self.index_file.is_file():
            return default
        try:
            data = json.loads(self.index_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {
                    "last_active_id": str(data.get("last_active_id") or ""),
                    "projects": list(data.get("projects") or []),
                }
        except Exception:
            pass
        return default

    def _write_atomic(self, target: Path, payload: dict[str, Any]) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(payload, indent=2, ensure_ascii=False)
        fd, tmp_name = tempfile.mkstemp(prefix=".proj_", suffix=".tmp", dir=str(target.parent))
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(raw)
            last_err: Exception | None = None
            for attempt in range(5):
                try:
                    os.replace(tmp, target)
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

    @staticmethod
    def make_project_id(platform: str, target_url: str) -> str:
        clean = f"{(platform or 'facebook').strip().lower()}::{(target_url or '').strip().lower().rstrip('/')}"
        return hashlib.sha1(clean.encode("utf-8")).hexdigest()[:14]

    def _project_path(self, project_id: str) -> Path:
        safe_id = "".join(c for c in str(project_id) if c.isalnum() or c in ("-", "_"))[:32] or "default"
        return self.root_dir / f"{safe_id}.json"

    def list_projects(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(p) for p in self._index.get("projects", [])]

    def get_last_active_id(self) -> str:
        with self._lock:
            return str(self._index.get("last_active_id") or "")

    def load_project(self, project_id: str) -> dict[str, Any] | None:
        if not project_id:
            return None
        with self._lock:
            path = self._project_path(project_id)
            if not path.is_file():
                return None
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                self._index["last_active_id"] = project_id
                self._write_atomic(self.index_file, self._index)
                return data
            except Exception:
                return None

    def load_last_active_project(self) -> dict[str, Any] | None:
        with self._lock:
            pid = str(self._index.get("last_active_id") or "")
            if not pid and self._index.get("projects"):
                pid = str(self._index["projects"][0].get("project_id") or "")
        if not pid:
            return None
        return self.load_project(pid)

    def save_project(
        self,
        platform: str,
        page_name: str,
        target_url: str,
        items: list[dict[str, Any]],
        project_id: str = "",
        merge_existing: bool = True,
    ) -> dict[str, Any]:
        """Save or merge a scanned Page project and set it as last_active."""
        plat = "Instagram" if str(platform or "").strip().lower() == "instagram" else "Facebook"
        pid = project_id or self.make_project_id(plat, target_url)
        now_iso = datetime.now().strftime("%Y-%m-%d %H:%M")

        with self._lock:
            path = self._project_path(pid)
            existing_by_id: dict[str, dict[str, Any]] = {}
            if merge_existing and path.is_file():
                try:
                    prev = json.loads(path.read_text(encoding="utf-8"))
                    for it in prev.get("items") or []:
                        if it.get("id"):
                            existing_by_id[str(it["id"])] = dict(it)
                except Exception:
                    pass

            merged_items: list[dict[str, Any]] = []
            seen_ids: set[str] = set()
            for idx, it in enumerate(items or []):
                rid = str(it.get("id") or "")
                if not rid or rid in seen_ids:
                    continue
                seen_ids.add(rid)
                prev_it = existing_by_id.get(rid, {})
                combined = dict(prev_it)
                combined.update(it)
                # Preserve existing enriched metadata/transcripts if new scan item didn't carry them
                for keep_key in ("thumbnail", "caption", "posted_at", "likes", "likes_text", "comments_count", "top_comments", "transcript", "transcript_source", "transcript_segments"):
                    if prev_it.get(keep_key) and not it.get(keep_key):
                        combined[keep_key] = prev_it[keep_key]
                combined["order"] = int(combined.get("order", idx))
                merged_items.append(combined)

            total_views = sum(int(i.get("views") or 0) for i in merged_items)
            project_doc = {
                "project_id": pid,
                "platform": plat,
                "page_name": (page_name or f"{plat} Page").strip(),
                "target_url": (target_url or "").strip(),
                "updated_at": now_iso,
                "count": len(merged_items),
                "total_views": total_views,
                "items": merged_items,
            }
            self._write_atomic(path, project_doc)

            summary = {
                "project_id": pid,
                "platform": plat,
                "page_name": project_doc["page_name"],
                "target_url": project_doc["target_url"],
                "updated_at": now_iso,
                "count": len(merged_items),
                "total_views": total_views,
            }
            projects = [p for p in self._index.get("projects", []) if p.get("project_id") != pid]
            projects.insert(0, summary)
            self._index["projects"] = projects[:50]
            self._index["last_active_id"] = pid
            self._write_atomic(self.index_file, self._index)
            return project_doc

    def update_reel_item(self, project_id: str, reel_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
        """Update metadata or edited transcript for a single Reel inside a saved project."""
        if not project_id or not reel_id:
            return None
        with self._lock:
            path = self._project_path(project_id)
            if not path.is_file():
                return None
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                return None

            updated_item = None
            for it in doc.get("items") or []:
                if str(it.get("id")) == str(reel_id):
                    it.update(patch or {})
                    updated_item = dict(it)
                    break
            if updated_item is None:
                return None

            doc["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
            self._write_atomic(path, doc)
            return updated_item

    def delete_project(self, project_id: str) -> list[dict[str, Any]]:
        with self._lock:
            self._project_path(project_id).unlink(missing_ok=True)
            projects = [p for p in self._index.get("projects", []) if p.get("project_id") != project_id]
            self._index["projects"] = projects
            if self._index.get("last_active_id") == project_id:
                self._index["last_active_id"] = projects[0]["project_id"] if projects else ""
            self._write_atomic(self.index_file, self._index)
            return [dict(p) for p in projects]
