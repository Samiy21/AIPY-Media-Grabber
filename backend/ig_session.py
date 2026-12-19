"""Instagram WebView2 session capture, Netscape cookies.txt writer, and cookie resolver."""

from __future__ import annotations

import email.utils
import http.cookiejar
import http.cookies
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from backend.utils import EDGE_WEBVIEW_UA, detect_platform

BASE_DIR = Path(__file__).resolve().parent.parent

SUPPORTED_COOKIE_BROWSERS = (
    "none",
    "ig_session",
    "chrome",
    "edge",
    "firefox",
    "brave",
    "opera",
    "vivaldi",
    "cookies_file",
)

INSTAGRAM_COOKIE_DOMAINS = (
    "instagram.com",
    "cdninstagram.com",
    "ig.me",
)

FACEBOOK_COOKIE_DOMAINS = (
    "facebook.com",
    "fb.com",
    "fbcdn.net",
    "messenger.com",
)


def get_app_data_dir() -> Path:
    """Return writable per-app data directory (AppData when frozen, ./data in dev)."""
    if getattr(sys, "frozen", False):
        local_app_data = os.environ.get("LOCALAPPDATA")
        root = Path(local_app_data) if local_app_data else (Path.home() / "AppData" / "Local")
        return root / "AIPY-Media-Grabber"
    return BASE_DIR / "data"


def get_webview_storage_dir() -> Path:
    """Return persistent WebView2 profile directory for saved logins."""
    path = get_app_data_dir() / "webview_profile"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_ig_cookies_file() -> Path:
    """Return path to the in-app Instagram Netscape cookies file."""
    return get_app_data_dir() / "instagram_cookies.txt"


def _parse_cookie_expires(raw_expires: Any) -> int:
    """Convert RFC-2822, datetime, or numeric expiry to Unix epoch seconds."""
    default_future = int(time.time()) + (90 * 86400)
    if raw_expires in (None, "", 0, "0"):
        return default_future
    if isinstance(raw_expires, (int, float)):
        val = int(raw_expires)
        return val if val > 0 else default_future
    if isinstance(raw_expires, datetime):
        dt = raw_expires if raw_expires.tzinfo else raw_expires.replace(tzinfo=timezone.utc)
        val = int(dt.timestamp())
        return val if val > 0 else default_future
    text = str(raw_expires).strip()
    if not text:
        return default_future
    try:
        num = int(float(text))
        return num if num > 0 else default_future
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(text)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            val = int(dt.timestamp())
            return val if val > 0 else default_future
    except Exception:
        pass
    return default_future


def _normalize_cookie_records(raw_cookies: Iterable[Any]) -> list[dict[str, Any]]:
    """Normalize SimpleCookie, CookieJar Cookie, or dict objects into flat dicts."""
    records: list[dict[str, Any]] = []
    for item in raw_cookies or []:
        if item is None:
            continue
        # http.cookies.SimpleCookie / BaseCookie (note: BaseCookie subclasses dict!)
        if isinstance(item, http.cookies.BaseCookie):
            for name, morsel in item.items():
                val = getattr(morsel, "value", "")
                domain = (morsel.get("domain") if hasattr(morsel, "get") else "") or ".instagram.com"
                path = (morsel.get("path") if hasattr(morsel, "get") else "") or "/"
                expires = morsel.get("expires") if hasattr(morsel, "get") else ""
                secure = bool(morsel.get("secure")) if hasattr(morsel, "get") else True
                records.append(
                    {
                        "name": str(name),
                        "value": str(val),
                        "domain": str(domain),
                        "path": str(path),
                        "expires": expires,
                        "secure": secure,
                    }
                )
            continue

        # http.cookiejar.Cookie
        if isinstance(item, http.cookiejar.Cookie) or (
            hasattr(item, "name") and hasattr(item, "value") and hasattr(item, "domain")
        ):
            records.append(
                {
                    "name": str(getattr(item, "name", "")),
                    "value": str(getattr(item, "value", "")),
                    "domain": str(getattr(item, "domain", ".instagram.com") or ".instagram.com"),
                    "path": str(getattr(item, "path", "/") or "/"),
                    "expires": getattr(item, "expires", None),
                    "secure": bool(getattr(item, "secure", True)),
                }
            )
            continue

        if isinstance(item, dict) and item.get("name"):
            records.append(
                {
                    "name": str(item["name"]),
                    "value": str(item.get("value", "")),
                    "domain": str(item.get("domain") or ".instagram.com"),
                    "path": str(item.get("path") or "/"),
                    "expires": item.get("expires"),
                    "secure": bool(item.get("secure", True)),
                }
            )
    return records


def _is_domain_match(domain: str, allowed_domains: tuple[str, ...]) -> bool:
    clean = (domain or "").strip().lower().lstrip(".")
    return any(clean == d or clean.endswith(f".{d}") for d in allowed_domains)


def _is_instagram_domain(domain: str) -> bool:
    return _is_domain_match(domain, INSTAGRAM_COOKIE_DOMAINS)


def _is_facebook_domain(domain: str) -> bool:
    return _is_domain_match(domain, FACEBOOK_COOKIE_DOMAINS)


def write_netscape_cookies(
    raw_cookies: Iterable[Any],
    target_path: str | Path | None = None,
) -> dict[str, Any]:
    """Write WebView/cookie records to a Netscape cookies.txt file atomically."""
    dst = Path(target_path) if target_path else get_ig_cookies_file()
    records = _normalize_cookie_records(raw_cookies)

    ig_records: dict[tuple[str, str, str], dict[str, Any]] = {}
    for rec in records:
        domain = rec["domain"].strip() or ".instagram.com"
        if not _is_instagram_domain(domain):
            continue
        name = rec["name"].strip()
        if not name:
            continue
        path = rec["path"].strip() or "/"
        key = (domain.lower(), path, name)
        ig_records[key] = {
            "domain": domain,
            "path": path,
            "name": name,
            "value": rec["value"],
            "expires": _parse_cookie_expires(rec.get("expires")),
            "secure": bool(rec.get("secure", True)),
        }

    lines = [
        "# Netscape HTTP Cookie File",
        "# Generated by AIPY Media Grabber",
        "",
    ]
    has_sessionid = False
    user_id = ""
    for entry in ig_records.values():
        domain = entry["domain"]
        if not domain.startswith(".") and domain.lower() == "instagram.com":
            domain = ".instagram.com"
        include_subdomains = "TRUE" if domain.startswith(".") else "FALSE"
        secure_flag = "TRUE" if entry["secure"] else "FALSE"
        value = entry["value"].replace("\r", "").replace("\n", "")
        if entry["name"] == "sessionid" and value:
            has_sessionid = True
        if entry["name"] == "ds_user_id" and value:
            user_id = value
        lines.append(
            f"{domain}\t{include_subdomains}\t{entry['path']}\t{secure_flag}\t{entry['expires']}\t{entry['name']}\t{value}"
        )

    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, dst)

    return {
        "connected": has_sessionid,
        "has_sessionid": has_sessionid,
        "user_id": user_id,
        "cookie_count": len(ig_records),
        "cookies_file": str(dst),
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }


def parse_netscape_cookies_metadata(cookies_path: str | Path) -> dict[str, Any]:
    """Inspect an existing Netscape cookies.txt file for active Instagram sessionid."""
    path = Path(cookies_path)
    if not path.is_file():
        return {
            "connected": False,
            "has_sessionid": False,
            "user_id": "",
            "cookie_count": 0,
            "cookies_file": str(path),
            "updated_at": "",
        }

    now = int(time.time())
    count = 0
    has_sessionid = False
    user_id = ""
    try:
        for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) < 7:
                continue
            domain, _, _, _, exp_str, name, value = parts[:7]
            if not _is_instagram_domain(domain):
                continue
            count += 1
            try:
                exp = int(exp_str)
            except ValueError:
                exp = 0
            not_expired = exp == 0 or exp > now
            if name == "sessionid" and value and not_expired:
                has_sessionid = True
            elif name == "ds_user_id" and value and not_expired:
                user_id = value
        mtime = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
    except Exception:
        mtime = ""

    return {
        "connected": has_sessionid,
        "has_sessionid": has_sessionid,
        "user_id": user_id,
        "cookie_count": count,
        "cookies_file": str(path),
        "updated_at": mtime,
    }


def import_ig_cookies_file(
    source_path: str | Path,
    cookies_path: str | Path | None = None,
) -> dict[str, Any]:
    """Import Instagram cookies from an exported Netscape cookies.txt (or JSON cookie list) into the active IG session file."""
    src = Path(source_path)
    dst = Path(cookies_path) if cookies_path else get_ig_cookies_file()
    if not src.is_file():
        return get_ig_session_status(dst)

    rows = read_netscape_cookies_for_domains(src, INSTAGRAM_COOKIE_DOMAINS)
    if not rows:
        try:
            import json

            raw = src.read_text(encoding="utf-8", errors="replace").strip()
            if raw.startswith("[") or raw.startswith("{"):
                parsed = json.loads(raw)
                items = parsed if isinstance(parsed, list) else parsed.get("cookies", [])
                if isinstance(items, list):
                    rows = items
        except Exception:
            rows = []

    if not rows:
        return get_ig_session_status(dst)
    return write_netscape_cookies(rows, target_path=dst)


def get_ig_session_status(
    cookies_path: str | Path | None = None,
    fallback_cookies_file: str | Path | None = None,
) -> dict[str, Any]:
    """Return current status of the in-app Instagram session (or imported IG cookies.txt)."""
    primary = parse_netscape_cookies_metadata(cookies_path or get_ig_cookies_file())
    if primary.get("connected"):
        return primary
    if fallback_cookies_file:
        fb_meta = parse_netscape_cookies_metadata(fallback_cookies_file)
        if fb_meta.get("connected"):
            return fb_meta
    return primary


def parse_facebook_cookies_metadata(cookies_path: str | Path) -> dict[str, Any]:
    """Inspect a Netscape cookies.txt file for active Facebook session cookies (c_user / xs)."""
    raw = str(cookies_path or "").strip()
    if not raw:
        return {
            "connected": False,
            "user_id": "",
            "cookie_count": 0,
            "cookies_file": "",
            "updated_at": "",
        }
    path = Path(raw)
    if not path.is_file():
        return {
            "connected": False,
            "user_id": "",
            "cookie_count": 0,
            "cookies_file": str(path),
            "updated_at": "",
        }

    now = int(time.time())
    count = 0
    has_c_user = False
    has_xs = False
    user_id = ""
    try:
        for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) < 7:
                continue
            domain, _, _, _, exp_str, name, value = parts[:7]
            if not _is_facebook_domain(domain):
                continue
            count += 1
            try:
                exp = int(exp_str)
            except ValueError:
                exp = 0
            not_expired = exp == 0 or exp > now
            if name == "c_user" and value and not_expired:
                has_c_user = True
                user_id = value
            elif name == "xs" and value and not_expired:
                has_xs = True
        mtime = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
    except Exception:
        mtime = ""

    return {
        "connected": has_c_user and has_xs,
        "user_id": user_id,
        "cookie_count": count,
        "cookies_file": str(path),
        "updated_at": mtime,
    }


def read_netscape_cookies_for_domains(
    cookies_path: str | Path,
    allowed_domains: tuple[str, ...] = FACEBOOK_COOKIE_DOMAINS,
) -> list[dict[str, Any]]:
    """Read Netscape cookie rows matching target domains for WebView2 CookieManager injection."""
    raw = str(cookies_path or "").strip()
    if not raw:
        return []
    path = Path(raw)
    if not path.is_file():
        return []

    now = int(time.time())
    rows: list[dict[str, Any]] = []
    try:
        for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) < 7:
                continue
            domain, _, cookie_path, secure_str, exp_str, name, value = parts[:7]
            if not _is_domain_match(domain, allowed_domains) or not name:
                continue
            try:
                exp = int(exp_str)
            except ValueError:
                exp = 0
            if exp > 0 and exp <= now:
                continue
            rows.append(
                {
                    "domain": domain.strip(),
                    "path": cookie_path.strip() or "/",
                    "secure": secure_str.strip().upper() == "TRUE",
                    "expires": exp,
                    "name": name.strip(),
                    "value": value,
                }
            )
    except Exception:
        return []
    return rows


def clear_ig_session(cookies_path: str | Path | None = None) -> dict[str, Any]:
    """Remove saved in-app Instagram cookies file."""
    path = Path(cookies_path) if cookies_path else get_ig_cookies_file()
    try:
        path.unlink(missing_ok=True)
    except Exception:
        pass
    return get_ig_session_status(path)


def is_cookie_extraction_error(msg: str) -> bool:
    """Return True if yt-dlp failed to read/decrypt browser cookies on Windows."""
    lower = (msg or "").lower()
    return any(
        kw in lower
        for kw in (
            "dpapi",
            "could not copy",
            "cookie database",
            "database is locked",
            "failed to decrypt",
            "permission denied",
        )
    )


def is_instagram_auth_error(msg: str) -> bool:
    """Return True when error indicates Instagram login/cookies/rate-limit gating."""
    lower = (msg or "").lower()
    return any(
        kw in lower
        for kw in (
            "empty media response",
            "login_required",
            "redirected to the login page",
            "rate-limit",
            "restricted video",
            "registered users",
            "instagram account cookies are no longer valid",
            "use --cookies",
            "cookies-from-browser",
            "sign in",
            "login",
            "private",
        )
    )


def is_account_rate_limit_or_checkpoint(msg: str) -> bool:
    """Return True when Meta/IG signals rate-limiting (429), automated behavior warning, or checkpoint."""
    lower = (msg or "").lower()
    return any(
        kw in lower
        for kw in (
            "http error 429",
            "429 too many requests",
            "too many requests",
            "rate-limit reached",
            "rate limit",
            "checkpoint_required",
            "challenge_required",
            "feedback_required",
            "automated behavior",
            "please wait a few minutes",
            "temporarily blocked",
            "try again later",
        )
    )


def resolve_cookie_options(
    url: str,
    cookies_browser: str = "none",
    cookies_file: str = "",
    ig_cookies_path: str | Path | None = None,
    fb_cookies_file: str = "",
) -> tuple[dict[str, Any], str]:
    """
    Resolve yt-dlp cookie options and return (ydl_cookie_opts, source_tag).

    Auto-applies saved Instagram session for Instagram links and saved Facebook
    cookies.txt for Facebook links when available, unifying User-Agent with Edge WebView2.
    """
    browser = (cookies_browser or "none").strip().lower()
    platform = detect_platform(url)
    ig_status = get_ig_session_status(ig_cookies_path)
    ig_file = ig_status["cookies_file"] if ig_status["connected"] else ""
    fb_file = (fb_cookies_file or "").strip()
    has_fb_file = bool(fb_file and os.path.isfile(fb_file))
    ua_headers = {"User-Agent": EDGE_WEBVIEW_UA}

    if browser == "cookies_file":
        cf = (cookies_file or "").strip()
        if cf and os.path.isfile(cf):
            return {"cookiefile": cf, "http_headers": dict(ua_headers)}, f"file:{Path(cf).name}"
        if platform == "Facebook" and has_fb_file:
            return {"cookiefile": fb_file, "http_headers": dict(ua_headers)}, f"fb:{Path(fb_file).name}"
        if platform == "Instagram" and ig_file:
            return {"cookiefile": ig_file, "http_headers": dict(ua_headers)}, "ig_session"
        return {}, "none"

    if browser == "ig_session":
        if ig_file:
            return {"cookiefile": ig_file, "http_headers": dict(ua_headers)}, "ig_session"
        return {}, "none"

    if platform == "Facebook" and has_fb_file and browser == "none":
        return {"cookiefile": fb_file, "http_headers": dict(ua_headers)}, f"fb:{Path(fb_file).name}"

    if browser in ("chrome", "edge", "firefox", "brave", "opera", "vivaldi"):
        return {"cookiesfrombrowser": (browser,)}, browser

    # Default 'none': auto-apply connected Instagram session for Instagram links
    if platform == "Instagram" and ig_file:
        return {"cookiefile": ig_file, "http_headers": dict(ua_headers)}, "ig_session"

    return {}, "none"
