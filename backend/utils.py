"""Utility helpers for timestamps, formatting, thumbnails, and subtitle cleanup."""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import html
import ipaddress
import os
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

EDGE_WEBVIEW_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
)
_BROWSER_UA = EDGE_WEBVIEW_UA

_GENERIC_MEDIA_TITLE_RE = re.compile(
    r"^(?:video|reel|clip|post|photo|facebook|instagram|tiktok|"
    r"(?:video|reel|post|photo)\s+by\s+.+|"
    r"ig\s+reel\s+\S+|reel\s*#?\s*\d+)$",
    re.IGNORECASE,
)


def resolve_smart_media_title(info: dict | None, fallback: str = "Untitled Media") -> str:
    """Extract a meaningful human title, replacing generic 'Video' / 'Video by user' with caption text."""
    if not isinstance(info, dict):
        return (fallback or "Untitled Media").strip()
    raw_title = str(info.get("title") or info.get("fulltitle") or "").strip()
    desc = str(info.get("description") or "").strip()

    # Handle '<Name> on Instagram: "actual caption"' pattern
    ig_quote = re.match(r'^.+?\s+on\s+Instagram:\s*["\u201c](.+?)["\u201d]?$', raw_title, re.IGNORECASE | re.DOTALL)
    if ig_quote:
        first_q = next((ln.strip() for ln in ig_quote.group(1).splitlines() if ln.strip()), "")
        if len(first_q) > 2:
            return first_q[:110]

    is_generic = (not raw_title) or bool(_GENERIC_MEDIA_TITLE_RE.match(raw_title))
    if is_generic and desc:
        lines = [ln.strip() for ln in desc.splitlines() if ln.strip()]
        # Prefer first line that isn't purely hashtags, falling back to first non-empty line
        non_hash = next((ln for ln in lines if not all(tok.startswith("#") for tok in ln.split())), "")
        chosen = non_hash or (lines[0] if lines else "")
        if chosen:
            return chosen[:110]

    if raw_title and not is_generic:
        return raw_title[:120]

    fb_clean = (fallback or "").strip()
    if fb_clean and not _GENERIC_MEDIA_TITLE_RE.match(fb_clean):
        return fb_clean[:120]
    return raw_title or fb_clean or "Untitled Media"


def detect_platform(url: str) -> str:
    """Detect source platform label from a media URL."""
    try:
        host = (urllib.parse.urlparse(url.strip()).hostname or "").lower()
    except Exception:
        host = ""
    if "youtube.com" in host or "youtu.be" in host or "music.youtube.com" in host:
        return "YouTube"
    if "instagram.com" in host or "instagr.am" in host:
        return "Instagram"
    if "tiktok.com" in host or "vm.tiktok.com" in host:
        return "TikTok"
    if "facebook.com" in host or "fb.watch" in host or "fb.com" in host:
        return "Facebook"
    if "twitter.com" in host or "x.com" in host:
        return "X"
    return "Web"


def is_valid_url(url: str) -> bool:
    """Return True if string looks like an HTTP(S) URL."""
    try:
        parsed = urllib.parse.urlparse(url.strip())
        return parsed.scheme in ("http", "https") and bool(parsed.netloc)
    except Exception:
        return False


def parse_timestamp(value: str | int | float | None) -> float | None:
    """Parse SS, MM:SS, or HH:MM:SS string into float seconds."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        if value < 0:
            raise ValueError("Timestamp cannot be negative")
        return float(value)

    text = str(value).strip()
    if not text:
        return None

    parts = text.split(":")
    if len(parts) > 3:
        raise ValueError(f"Invalid timestamp format: '{text}'")

    try:
        nums = [float(p.strip()) for p in parts]
    except ValueError as exc:
        raise ValueError(f"Invalid timestamp format: '{text}'") from exc

    if any(n < 0 for n in nums):
        raise ValueError("Timestamp cannot be negative")

    if len(nums) == 1:
        return nums[0]
    if len(nums) == 2:
        minutes, seconds = nums
        if seconds >= 60:
            raise ValueError("Seconds must be < 60 in MM:SS format")
        return minutes * 60.0 + seconds
    hours, minutes, seconds = nums
    if minutes >= 60 or seconds >= 60:
        raise ValueError("Minutes and seconds must be < 60 in HH:MM:SS format")
    return hours * 3600.0 + minutes * 60.0 + seconds


def validate_trim_range(
    start_str: str | None,
    end_str: str | None,
) -> tuple[float | None, float | None]:
    """Validate optional From/To timestamps. Supports From-only, To-only, or both."""
    start = parse_timestamp(start_str)
    end = parse_timestamp(end_str)

    if start is None and end is None:
        return None, None
    if start is None and end is not None:
        if end <= 0:
            raise ValueError("End timestamp ('To') must be greater than 00:00")
        return 0.0, end
    if start is not None and end is None:
        return start, None
    assert start is not None and end is not None
    if end <= start:
        raise ValueError("'To' timestamp must be greater than 'From' timestamp")
    return start, end


def format_duration(seconds: int | float | None) -> str:
    """Format duration in seconds into MM:SS or HH:MM:SS."""
    if seconds is None or seconds < 0:
        return "--:--"
    total = int(round(seconds))
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def format_bytes(size: int | float | None) -> str:
    """Format byte count into human-readable string."""
    if not size or size <= 0:
        return "--"
    units = ["B", "KB", "MB", "GB", "TB"]
    val = float(size)
    idx = 0
    while val >= 1024 and idx < len(units) - 1:
        val /= 1024.0
        idx += 1
    return f"{val:.1f} {units[idx]}" if idx > 0 else f"{int(val)} B"


def format_speed(bps: float | None) -> str:
    """Format download speed in bytes/sec."""
    if not bps or bps <= 0:
        return "--"
    mbps = bps / (1024.0 * 1024.0)
    if mbps >= 0.1:
        return f"{mbps:.2f} MB/s"
    kbps = bps / 1024.0
    return f"{kbps:.0f} KB/s"


def format_eta(seconds: int | float | None) -> str:
    """Format ETA seconds into short string."""
    if seconds is None or seconds < 0:
        return "--"
    total = int(round(seconds))
    if total < 60:
        return f"{total}s"
    mins, secs = divmod(total, 60)
    if mins < 60:
        return f"{mins}m {secs:02d}s"
    hrs, mins = divmod(mins, 60)
    return f"{hrs}h {mins:02d}m"


def safe_filename(name: str, max_len: int = 120) -> str:
    """Sanitize string for safe Windows filename."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name or "media").strip(". ")
    cleaned = re.sub(r"\s+", " ", cleaned)
    return (cleaned[:max_len].strip() or "media")


def is_safe_public_http_url(url: str, *, require_https: bool = False) -> bool:
    """Reject non-HTTP(S) schemes and loopback/private/link-local hosts to prevent SSRF."""
    try:
        parsed = urllib.parse.urlparse((url or "").strip())
    except Exception:
        return False
    scheme = (parsed.scheme or "").lower()
    if require_https:
        if scheme != "https":
            return False
    elif scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").strip().lower()
    if not host or host in ("localhost", "localhost.localdomain"):
        return False
    try:
        ip = ipaddress.ip_address(host)
        return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified)
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if scheme == "https" else 80), type=socket.SOCK_STREAM)
        if not infos:
            return False
        for info in infos:
            addr = info[4][0]
            ip = ipaddress.ip_address(addr)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
                return False
        return True
    except Exception:
        return False


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not is_safe_public_http_url(newurl):
            raise urllib.error.HTTPError(newurl, 403, "Blocked unsafe redirect target", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_thumbnail_data_url(url: str | None, timeout: int = 8) -> str:
    """Proxy thumbnail image to base64 data URL with SSRF protection so WebView2 never hits CORS/hotlink blocks."""
    if not url or not isinstance(url, str):
        return ""
    if url.startswith("data:image/"):
        return url
    if not is_safe_public_http_url(url):
        return ""

    referer = ""
    lower = url.lower()
    if "cdninstagram" in lower or "instagram" in lower or "fbcdn" in lower:
        referer = "https://www.instagram.com/"
    elif "tiktok" in lower:
        referer = "https://www.tiktok.com/"

    headers = {"User-Agent": _BROWSER_UA}
    if referer:
        headers["Referer"] = referer

    try:
        opener = urllib.request.build_opener(_SafeRedirectHandler())
        req = urllib.request.Request(url, headers=headers)
        with opener.open(req, timeout=timeout) as resp:
            ctype = (resp.headers.get("Content-Type") or "image/jpeg").split(";")[0].strip().lower()
            if not ctype.startswith("image/"):
                ctype = "image/jpeg"
            raw = resp.read(2 * 1024 * 1024 + 1)
            if not raw or len(raw) > 2 * 1024 * 1024:
                return url
            encoded = base64.b64encode(raw).decode("ascii")
            return f"data:{ctype};base64,{encoded}"
    except Exception:
        return url


_TS_LINE_RE = re.compile(
    r"^\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d{3})?\s*-->\s*\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d{3})?"
)
_TAG_RE = re.compile(r"<[^>]+>|\{\\[^}]+\}")


def clean_subtitle_to_txt(sub_path: str | Path, txt_path: str | Path | None = None) -> str:
    """Convert .srt or .vtt subtitle file into a clean, deduplicated UTF-8 .txt transcript."""
    src = Path(sub_path)
    dst = Path(txt_path) if txt_path else src.with_suffix(".txt")

    raw_text = src.read_text(encoding="utf-8", errors="replace")
    lines_out: list[str] = []
    last_line = ""

    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.upper().startswith("WEBVTT") or line.startswith(("Kind:", "Language:", "NOTE ")):
            continue
        if line.isdigit():
            continue
        if _TS_LINE_RE.match(line):
            continue

        cleaned = _TAG_RE.sub("", line)
        cleaned = html.unescape(cleaned).strip()
        cleaned = re.sub(r"\s+", " ", cleaned)
        if not cleaned:
            continue
        # Deduplicate adjacent identical or prefix-overlapping auto-caption lines
        if cleaned == last_line:
            continue
        if last_line and cleaned.startswith(last_line) and len(cleaned) > len(last_line):
            lines_out[-1] = cleaned
            last_line = cleaned
            continue
        lines_out.append(cleaned)
        last_line = cleaned

    transcript = "\n".join(lines_out).strip() + ("\n" if lines_out else "")
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(transcript, encoding="utf-8")
    return str(dst)


_URL_TOKEN_RE = re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE)
_RANGE_TOKEN_RE = re.compile(r"^(\d+)\s*-\s*(\d+)$")
_CF_UNICODETEXT = 13


def read_windows_clipboard_text() -> str:
    """Safely read Unicode text from the Windows clipboard without WebView2 prompts."""
    if os.name != "nt":
        return ""
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = wintypes.BOOL
        user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
        user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
        user32.GetClipboardData.argtypes = [wintypes.UINT]
        user32.GetClipboardData.restype = wintypes.HANDLE

        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalUnlock.restype = wintypes.BOOL

        opened = bool(user32.OpenClipboard(None))
        if not opened:
            time.sleep(0.025)
            opened = bool(user32.OpenClipboard(None))
        if not opened:
            return ""

        try:
            if not user32.IsClipboardFormatAvailable(_CF_UNICODETEXT):
                return ""
            handle = user32.GetClipboardData(_CF_UNICODETEXT)
            if not handle:
                return ""
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                return ""
            try:
                text = ctypes.wstring_at(ptr)
                return text or ""
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()
    except Exception:
        return ""


def extract_urls_from_text(text: str | None) -> list[str]:
    """Extract deduplicated valid HTTP(S) URLs from text, preserving order."""
    if not text or not isinstance(text, str):
        return []
    urls: list[str] = []
    seen: set[str] = set()
    for match in _URL_TOKEN_RE.finditer(text):
        cand = match.group(0).rstrip(".,;:!?'\"<>")
        while cand:
            if cand.endswith(")") and cand.count(")") > cand.count("("):
                cand = cand[:-1].rstrip(".,;:!?'\"<>")
            elif cand.endswith("]") and cand.count("]") > cand.count("["):
                cand = cand[:-1].rstrip(".,;:!?'\"<>")
            elif cand.endswith("}") and cand.count("}") > cand.count("{"):
                cand = cand[:-1].rstrip(".,;:!?'\"<>")
            else:
                break
        if cand and is_valid_url(cand) and cand not in seen:
            seen.add(cand)
            urls.append(cand)
    return urls


def parse_index_range(expr: str | None, max_index: int) -> list[int]:
    """Parse 1-based index/range expressions like '1-5, 8, 10-12' within 1..max_index."""
    if not expr or max_index < 1:
        return []
    selected: set[int] = set()
    for raw_token in re.split(r"[,;]+", str(expr)):
        token = raw_token.strip()
        if not token:
            continue
        if token.isdigit():
            idx = int(token)
            if 1 <= idx <= max_index:
                selected.add(idx)
            continue
        match = _RANGE_TOKEN_RE.match(token)
        if match:
            a = int(match.group(1))
            b = int(match.group(2))
            lo = max(1, min(a, b))
            hi = min(max_index, max(a, b))
            if lo <= hi:
                selected.update(range(lo, hi + 1))
    return sorted(selected)
