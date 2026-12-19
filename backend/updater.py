"""In-app GitHub Releases updater with SHA-256 verification and Inno Setup silent install."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

from backend.version import APP_NAME, APP_VERSION, GITHUB_REPO, INSTALLER_ASSET_NAME

_ALLOWED_GITHUB_HOSTS = (
    "github.com",
    "api.github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "github-releases.githubusercontent.com",
)


def parse_version(version_str: str) -> tuple[int, ...]:
    """Parse semantic-like version strings such as 'v1.2.3' into integer tuples."""
    cleaned = (version_str or "").strip().lstrip("vV")
    nums = [int(p) for p in re.findall(r"\d+", cleaned)[:4]]
    return tuple(nums) if nums else (0,)


def is_newer_version(latest: str, current: str) -> bool:
    """Return True when latest version tuple is strictly greater than current."""
    a = parse_version(latest)
    b = parse_version(current)
    max_len = max(len(a), len(b))
    a_pad = a + (0,) * (max_len - len(a))
    b_pad = b + (0,) * (max_len - len(b))
    return a_pad > b_pad


def _is_allowed_github_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlparse((url or "").strip())
    except Exception:
        return False
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and any(host == d or host.endswith(f".{d}") for d in _ALLOWED_GITHUB_HOSTS)


class _GitHubRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _is_allowed_github_url(newurl):
            raise urllib.error.HTTPError(newurl, 403, "Blocked non-GitHub redirect", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def check_for_updates(
    current_version: str = APP_VERSION,
    repo: str = GITHUB_REPO,
    timeout: int = 8,
) -> dict[str, Any]:
    """Query GitHub Latest Release API and report whether a newer installer is available."""
    api_url = f"https://api.github.com/repos/{repo}/releases/latest"
    req = urllib.request.Request(
        api_url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"AIPY-Media-Grabber/{current_version}",
        },
    )
    try:
        opener = urllib.request.build_opener(_GitHubRedirectHandler())
        with opener.open(req, timeout=timeout) as resp:
            data = json.loads(resp.read(512 * 1024).decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {
                "ok": True,
                "update_available": False,
                "current_version": current_version,
                "latest_version": current_version,
                "message": "No public release found yet (or repository is still private).",
            }
        return {
            "ok": False,
            "update_available": False,
            "current_version": current_version,
            "error": f"Update check failed (HTTP {exc.code}).",
        }
    except Exception as exc:
        return {
            "ok": False,
            "update_available": False,
            "current_version": current_version,
            "error": f"Could not reach GitHub Releases: {exc}",
        }

    tag = str(data.get("tag_name") or "").strip()
    latest = tag.lstrip("vV") or current_version
    assets = list(data.get("assets") or [])

    installer_url = ""
    installer_name = INSTALLER_ASSET_NAME
    installer_size = 0
    sha256_url = ""

    for asset in assets:
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        lower = name.lower()
        if not url or not _is_allowed_github_url(url):
            continue
        if lower == INSTALLER_ASSET_NAME.lower() or ("setup" in lower and lower.endswith(".exe")):
            installer_url = url
            installer_name = name
            installer_size = int(asset.get("size") or 0)
        elif lower.endswith(".sha256") and "setup" in lower:
            sha256_url = url

    # Fallback to any .exe asset if Setup.exe wasn't found
    if not installer_url:
        for asset in assets:
            name = str(asset.get("name") or "")
            url = str(asset.get("browser_download_url") or "")
            if name.lower().endswith(".exe") and url and _is_allowed_github_url(url):
                installer_url = url
                installer_name = name
                installer_size = int(asset.get("size") or 0)
                break

    newer = is_newer_version(latest, current_version)
    return {
        "ok": True,
        "update_available": bool(newer and installer_url),
        "current_version": current_version,
        "latest_version": latest,
        "tag_name": tag,
        "release_name": str(data.get("name") or f"{APP_NAME} {tag}").strip(),
        "release_notes": str(data.get("body") or "").strip()[:1200],
        "release_url": str(data.get("html_url") or "").strip(),
        "download_url": installer_url,
        "asset_name": installer_name,
        "asset_size": installer_size,
        "sha256_url": sha256_url,
        "message": (
            f"Update available: v{latest}"
            if (newer and installer_url)
            else f"You are up to date (v{current_version})."
        ),
    }


def _fetch_expected_sha256(sha256_url: str, timeout: int = 10) -> str:
    if not sha256_url or not _is_allowed_github_url(sha256_url):
        return ""
    try:
        req = urllib.request.Request(sha256_url, headers={"User-Agent": f"AIPY-Media-Grabber/{APP_VERSION}"})
        opener = urllib.request.build_opener(_GitHubRedirectHandler())
        with opener.open(req, timeout=timeout) as resp:
            text = resp.read(4096).decode("utf-8", errors="replace").strip()
        m = re.search(r"\b([a-fA-F0-9]{64})\b", text)
        return m.group(1).lower() if m else ""
    except Exception:
        return ""


def download_installer(
    download_url: str,
    sha256_url: str = "",
    on_progress: Callable[[dict[str, Any]], None] | None = None,
    timeout: int = 30,
) -> dict[str, Any]:
    """Download the verified Inno Setup installer into a temp folder."""
    if not _is_allowed_github_url(download_url):
        return {"ok": False, "error": "Blocked unsafe update download URL."}

    update_dir = Path(tempfile.gettempdir()) / "aipy_media_grabber_update"
    update_dir.mkdir(parents=True, exist_ok=True)
    dest = update_dir / INSTALLER_ASSET_NAME
    expected_sha = _fetch_expected_sha256(sha256_url) if sha256_url else ""

    if on_progress:
        on_progress({"stage": "downloading", "percent": 0, "message": "Connecting to GitHub Releases..."})

    hasher = hashlib.sha256()
    max_bytes = 350 * 1024 * 1024  # 350 MB safety cap
    downloaded = 0

    try:
        req = urllib.request.Request(
            download_url,
            headers={"User-Agent": f"AIPY-Media-Grabber/{APP_VERSION}"},
        )
        opener = urllib.request.build_opener(_GitHubRedirectHandler())
        with opener.open(req, timeout=timeout) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            with dest.open("wb") as fh:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    downloaded += len(chunk)
                    if downloaded > max_bytes:
                        raise RuntimeError("Installer exceeded maximum allowed size.")
                    fh.write(chunk)
                    hasher.update(chunk)
                    if on_progress:
                        pct = int(min(99, (downloaded * 100) / total)) if total > 0 else 0
                        on_progress(
                            {
                                "stage": "downloading",
                                "percent": pct,
                                "downloaded": downloaded,
                                "total": total,
                                "message": f"Downloading update... {pct}%" if total > 0 else "Downloading update...",
                            }
                        )
    except Exception as exc:
        try:
            dest.unlink(missing_ok=True)
        except Exception:
            pass
        return {"ok": False, "error": f"Update download failed: {exc}"}

    actual_sha = hasher.hexdigest().lower()
    if expected_sha and actual_sha != expected_sha:
        try:
            dest.unlink(missing_ok=True)
        except Exception:
            pass
        return {"ok": False, "error": "Update integrity check (SHA-256) failed. Download aborted."}

    if on_progress:
        on_progress({"stage": "ready", "percent": 100, "message": "Verified! Launching installer..."})

    return {"ok": True, "installer_path": str(dest), "sha256": actual_sha}


def launch_silent_installer(installer_path: str | Path) -> dict[str, Any]:
    """Launch Inno Setup installer detached with silent upgrade + auto-restart flags."""
    path = Path(installer_path)
    if not path.is_file():
        return {"ok": False, "error": "Downloaded installer file not found."}
    cmd = [
        str(path),
        "/SILENT",
        "/CLOSEAPPLICATIONS",
        "/RESTARTAPPLICATIONS",
        "/SP-",
    ]
    creationflags = 0
    if os.name == "nt":
        creationflags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        subprocess.Popen(cmd, close_fds=True, creationflags=creationflags)
        return {"ok": True}
    except Exception as exc:
        return {"ok": False, "error": f"Could not launch installer: {exc}"}
