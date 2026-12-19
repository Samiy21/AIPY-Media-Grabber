"""Smart Link Analyzer powered by yt-dlp Python API."""

from __future__ import annotations

import re
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from backend.env_check import find_ffmpeg
from backend.ig_session import (
    get_ig_cookies_file,
    get_ig_session_status,
    is_cookie_extraction_error,
    is_instagram_auth_error,
    resolve_cookie_options,
)
from backend.utils import (
    detect_platform,
    fetch_thumbnail_data_url,
    format_bytes,
    format_duration,
    is_valid_url,
    resolve_smart_media_title,
)

_YTDLP_IMPORT_LOCK = threading.Lock()
_CACHE_LOCK = threading.Lock()
_ANALYZE_CACHE: dict[tuple[str, str, str], tuple[float, dict[str, Any]]] = {}
_ANALYZE_CACHE_TTL = 300.0
_ANALYZE_CACHE_MAX = 48
_THUMB_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="thumb-proxy")


def _get_ytdlp():
    with _YTDLP_IMPORT_LOCK:
        import yt_dlp  # type: ignore

        return yt_dlp


def is_explicit_playlist_url(url: str) -> bool:
    """Return True only when URL explicitly points to a playlist/channel rather than a single video."""
    try:
        parsed = urllib.parse.urlparse(url.strip())
        host = (parsed.hostname or "").lower()
        path = parsed.path.lower()
        qs = urllib.parse.parse_qs(parsed.query)
        if "youtube.com" in host or "music.youtube.com" in host:
            if path.startswith("/playlist") or path.endswith("/playlists"):
                return True
            if "list" in qs and "v" not in qs:
                return True
            return False
        if "youtu.be" in host:
            return False
    except Exception:
        pass
    return False


def clear_analyze_cache() -> None:
    with _CACHE_LOCK:
        _ANALYZE_CACHE.clear()

QUALITY_LADDER = [
    (2160, "video_2160", "4K MP4 (2160p)"),
    (1440, "video_1440", "2K MP4 (1440p)"),
    (1080, "video_1080", "1080p Full HD MP4"),
    (720, "video_720", "720p HD MP4"),
    (480, "video_480", "480p SD MP4"),
    (360, "video_360", "360p MP4"),
]

AUDIO_PRESETS = [
    {"id": "audio_mp3", "label": "Audio MP3 (320 kbps)", "kind": "audio", "ext": "mp3"},
    {"id": "audio_m4a", "label": "Audio M4A (Best)", "kind": "audio", "ext": "m4a"},
    {"id": "audio_wav", "label": "Audio WAV (Lossless)", "kind": "audio", "ext": "wav"},
]


def _friendly_ytdlp_error(exc: Exception, cookies_browser: str, platform: str = "") -> str:
    msg = re.sub(r"\x1b\[[0-9;]*m", "", str(exc)).strip()
    if is_cookie_extraction_error(msg) and cookies_browser not in ("none", "ig_session", "cookies_file"):
        hint = (
            "Click 'Connect Instagram' below (no Chrome/Edge issues), "
            "or switch to Firefox / a cookies.txt file."
            if platform == "Instagram"
            else f"Close {cookies_browser.title()} completely and retry, or switch to Firefox / a cookies.txt file."
        )
        return (
            f"Windows blocked reading {cookies_browser.title()} cookies (browser open or DPAPI encrypted). "
            f"{hint}"
        )
    if is_instagram_auth_error(msg) or (platform == "Instagram" and "empty media response" in msg.lower()):
        if get_ig_session_status()["connected"]:
            return (
                "Instagram rejected or expired the current session for this reel. "
                "Try 'Connect Instagram' to refresh your login, or use Firefox / cookies.txt."
            )
        return (
            "Instagram requires a logged-in session for this reel (or temporarily rate-limited anonymous access). "
            "Click 'Connect Instagram' once to download any public or login-gated reel."
        )
    lower = msg.lower()
    if "sign in" in lower or "login" in lower or "private" in lower or "cookies" in lower:
        return (
            "This media requires login or cookies. Try Connect Instagram, Firefox, or a cookies.txt file. "
            f"Detail: {msg}"
        )
    return msg


def _normalize_vcodec(raw: str | None) -> str:
    if not raw or raw == "none":
        return ""
    low = str(raw).lower()
    if low.startswith("avc1") or "h264" in low or "x264" in low:
        return "H.264"
    if low.startswith("vp09") or low.startswith("vp9"):
        return "VP9"
    if low.startswith("vp08") or low.startswith("vp8"):
        return "VP8"
    if low.startswith("av01") or low.startswith("av1"):
        return "AV1"
    if low.startswith(("hev1", "hvc1")) or "hevc" in low or "h265" in low or "x265" in low:
        return "H.265"
    return str(raw).split(".")[0].upper()


def _normalize_acodec(raw: str | None) -> str:
    if not raw or raw == "none":
        return ""
    low = str(raw).lower()
    if low.startswith("mp4a") or "aac" in low:
        return "AAC"
    if "opus" in low:
        return "Opus"
    if "vorbis" in low:
        return "Vorbis"
    if "mp3" in low or "mp4a.6b" in low:
        return "MP3"
    if "pcm" in low or "wav" in low:
        return "PCM"
    if "flac" in low:
        return "FLAC"
    return str(raw).split(".")[0].upper()


def _format_bitrate_text(tbr_kbps: float | None) -> str:
    if not tbr_kbps or tbr_kbps <= 0:
        return ""
    if tbr_kbps >= 1000.0:
        return f"~{tbr_kbps / 1000.0:.1f} Mbps"
    return f"~{int(round(tbr_kbps))} kbps"


def _format_fps_text(fps: float | int | None) -> str:
    if not fps or fps <= 0:
        return ""
    val = float(fps)
    return f"{int(val)}fps" if val.is_integer() else f"{val:.1f}fps"


def _build_video_detail_text(
    width: int | None,
    height: int | None,
    fps: float | int | None,
    vcodec: str,
    acodec: str,
    tbr_kbps: float | None,
) -> str:
    parts: list[str] = []
    if width and height:
        parts.append(f"{width}x{height}")
    elif height:
        parts.append(f"{height}p")
    fps_txt = _format_fps_text(fps)
    if fps_txt:
        parts.append(fps_txt)
    if vcodec and acodec:
        parts.append(f"{vcodec} + {acodec}")
    elif vcodec or acodec:
        parts.append(vcodec or acodec)
    br_txt = _format_bitrate_text(tbr_kbps)
    if br_txt:
        parts.append(br_txt)
    return " • ".join(parts)


def _estimate_format_bytes(fmt: dict[str, Any], duration: float) -> int:
    size = fmt.get("filesize") or fmt.get("filesize_approx") or 0
    if size:
        return int(size)
    rate = fmt.get("tbr") or fmt.get("vbr") or fmt.get("abr") or 0
    if rate and duration > 0:
        return int(round((float(rate) * 1000.0 / 8.0) * duration))
    return 0


def _pick_best_video_format(formats: list[dict[str, Any]], duration: float) -> dict[str, Any] | None:
    if not formats:
        return None

    def score(fmt: dict[str, Any]) -> tuple[int, int, float, int]:
        h = int(fmt.get("height") or 0)
        is_avc = 1 if _normalize_vcodec(fmt.get("vcodec")) == "H.264" else 0
        tbr = float(fmt.get("tbr") or fmt.get("vbr") or 0.0)
        size = _estimate_format_bytes(fmt, duration)
        return (h, is_avc, tbr, size)

    return max(formats, key=score)


def extract_quality_options(info: dict[str, Any]) -> list[dict[str, Any]]:
    """Build real available quality options with codec, FPS, bitrate, and size telemetry."""
    formats = info.get("formats") or []
    duration = float(info.get("duration") or 0)

    audio_formats: list[dict[str, Any]] = []
    video_formats: list[dict[str, Any]] = []

    for fmt in formats:
        vcodec = fmt.get("vcodec") or "none"
        acodec = fmt.get("acodec") or "none"
        if vcodec == "none" and acodec != "none":
            audio_formats.append(fmt)
        elif vcodec != "none":
            video_formats.append(fmt)

    def audio_score(fmt: dict[str, Any]) -> tuple[float, int]:
        abr = float(fmt.get("abr") or fmt.get("tbr") or 0.0)
        sz = _estimate_format_bytes(fmt, duration)
        return (abr, sz)

    best_audio = max(audio_formats, key=audio_score) if audio_formats else None
    m4a_candidates = [
        f
        for f in audio_formats
        if (f.get("ext") or "").lower() == "m4a" or _normalize_acodec(f.get("acodec")) == "AAC"
    ]
    best_m4a_audio = max(m4a_candidates, key=audio_score) if m4a_candidates else best_audio

    def resolve_audio_meta(afmt: dict[str, Any] | None) -> tuple[str, float | None, int]:
        if not afmt:
            return "", None, 0
        ac = _normalize_acodec(afmt.get("acodec"))
        sz = _estimate_format_bytes(afmt, duration)
        abr_raw = afmt.get("abr") or afmt.get("tbr")
        if abr_raw:
            abr_val: float | None = round(float(abr_raw), 1)
        elif sz and duration > 0:
            abr_val = round((sz * 8.0) / (duration * 1000.0), 1)
        else:
            abr_val = None
        return ac, abr_val, sz

    chosen_merge_audio = best_m4a_audio or best_audio
    merge_acodec, merge_abr, merge_asize = resolve_audio_meta(chosen_merge_audio)

    def make_video_option(preset_id: str, label: str, height_val: int, vfmt: dict[str, Any] | None) -> dict[str, Any]:
        if not vfmt:
            return {
                "id": preset_id,
                "label": label,
                "kind": "video",
                "height": height_val,
                "width": None,
                "fps": None,
                "vcodec": "",
                "acodec": "",
                "vbr_kbps": None,
                "abr_kbps": None,
                "tbr_kbps": None,
                "est_bytes": None,
                "size_text": "",
                "detail_text": "",
            }

        w = int(vfmt.get("width") or 0) or None
        h = int(vfmt.get("height") or 0) or height_val or None
        fps_raw = vfmt.get("fps")
        fps_val: float | int | None = None
        if fps_raw:
            fnum = float(fps_raw)
            fps_val = int(fnum) if fnum.is_integer() else round(fnum, 1)

        vc = _normalize_vcodec(vfmt.get("vcodec"))
        raw_ac = vfmt.get("acodec") or "none"
        vsize = _estimate_format_bytes(vfmt, duration)

        if raw_ac == "none":
            ac = merge_acodec
            abr_val = merge_abr
            vbr_raw = vfmt.get("vbr") or vfmt.get("tbr")
            if vbr_raw:
                vbr_val: float | None = round(float(vbr_raw), 1)
            elif vsize and duration > 0:
                vbr_val = round((vsize * 8.0) / (duration * 1000.0), 1)
            else:
                vbr_val = None
            tbr_val: float | None = (
                round((vbr_val or 0.0) + (abr_val or 0.0), 1)
                if (vbr_val is not None or abr_val is not None)
                else None
            )
            est = vsize + merge_asize if vsize else (
                int(round((tbr_val * 1000.0 / 8.0) * duration)) if (tbr_val and duration > 0) else None
            )
        else:
            ac = _normalize_acodec(raw_ac)
            vbr_raw = vfmt.get("vbr")
            abr_raw = vfmt.get("abr")
            tbr_raw = vfmt.get("tbr")
            vbr_val = round(float(vbr_raw), 1) if vbr_raw else None
            abr_val = round(float(abr_raw), 1) if abr_raw else None
            if tbr_raw:
                tbr_val = round(float(tbr_raw), 1)
            elif vbr_val is not None or abr_val is not None:
                tbr_val = round((vbr_val or 0.0) + (abr_val or 0.0), 1)
            elif vsize and duration > 0:
                tbr_val = round((vsize * 8.0) / (duration * 1000.0), 1)
            else:
                tbr_val = None
            est = vsize if vsize else (
                int(round((tbr_val * 1000.0 / 8.0) * duration)) if (tbr_val and duration > 0) else None
            )

        est_out = int(est) if est and est > 0 else None
        return {
            "id": preset_id,
            "label": label,
            "kind": "video",
            "height": h,
            "width": w,
            "fps": fps_val,
            "vcodec": vc,
            "acodec": ac,
            "vbr_kbps": vbr_val,
            "abr_kbps": abr_val,
            "tbr_kbps": tbr_val,
            "est_bytes": est_out,
            "size_text": f"~{format_bytes(est_out)}" if est_out else "",
            "detail_text": _build_video_detail_text(w, h, fps_val, vc, ac, tbr_val),
        }

    options: list[dict[str, Any]] = []
    heights = [int(f.get("height") or 0) for f in video_formats if int(f.get("height") or 0) > 0]
    max_height = max(heights, default=0)

    if video_formats:
        ladder_formats: list[tuple[int, dict[str, Any]]] = []
        if max_height > 0:
            for threshold, preset_id, label in QUALITY_LADDER:
                matching = [
                    f
                    for f in video_formats
                    if threshold - 20 <= int(f.get("height") or 0) <= threshold + 80
                ]
                if not matching and threshold <= max_height and threshold in (1080, 720, 480, 360):
                    matching = [
                        f for f in video_formats if 0 < int(f.get("height") or 0) <= threshold
                    ]
                if matching:
                    chosen = _pick_best_video_format(matching, duration)
                    if chosen:
                        opt = make_video_option(preset_id, label, threshold, chosen)
                        opt["height"] = threshold
                        options.append(opt)
                        ladder_formats.append((threshold, chosen))

        best_vfmt = _pick_best_video_format(video_formats, duration)
        best_label = f"Best Available MP4 ({max_height}p)" if max_height else "Best Available MP4"
        best_opt = make_video_option("video_best", best_label, max_height or 1080, best_vfmt)
        if not options:
            options.append(best_opt)
        else:
            options.insert(0, best_opt)

    src_acodec, src_abr, _ = resolve_audio_meta(best_audio)
    m4a_acodec, m4a_abr, m4a_size = resolve_audio_meta(best_m4a_audio)

    for audio in AUDIO_PRESETS:
        aid = audio["id"]
        if aid == "audio_mp3":
            abr_val = 320.0
            est_out = int(round((abr_val * 1000.0 / 8.0) * duration)) if duration > 0 else None
            src_note = f" (from {src_acodec} {int(round(src_abr))}k)" if (src_acodec and src_abr) else ""
            options.append(
                {
                    "id": aid,
                    "label": audio["label"],
                    "kind": "audio",
                    "height": 0,
                    "width": None,
                    "fps": None,
                    "vcodec": "",
                    "acodec": "MP3",
                    "vbr_kbps": None,
                    "abr_kbps": abr_val,
                    "tbr_kbps": abr_val,
                    "est_bytes": est_out,
                    "size_text": f"~{format_bytes(est_out)}" if est_out else "",
                    "detail_text": f"320 kbps MP3{src_note}",
                }
            )
        elif aid == "audio_m4a":
            ac_label = m4a_acodec or "AAC"
            est_out = (
                m4a_size
                if m4a_size > 0
                else (int(round((m4a_abr * 1000.0 / 8.0) * duration)) if (m4a_abr and duration > 0) else None)
            )
            detail = f"{int(round(m4a_abr))} kbps {ac_label}" if m4a_abr else f"Best {ac_label} / M4A"
            options.append(
                {
                    "id": aid,
                    "label": audio["label"],
                    "kind": "audio",
                    "height": 0,
                    "width": None,
                    "fps": None,
                    "vcodec": "",
                    "acodec": ac_label,
                    "vbr_kbps": None,
                    "abr_kbps": m4a_abr,
                    "tbr_kbps": m4a_abr,
                    "est_bytes": est_out,
                    "size_text": f"~{format_bytes(est_out)}" if est_out else "",
                    "detail_text": detail,
                }
            )
        elif aid == "audio_wav":
            abr_val = 1411.2
            est_out = int(round((abr_val * 1000.0 / 8.0) * duration)) if duration > 0 else None
            options.append(
                {
                    "id": aid,
                    "label": audio["label"],
                    "kind": "audio",
                    "height": 0,
                    "width": None,
                    "fps": None,
                    "vcodec": "",
                    "acodec": "PCM",
                    "vbr_kbps": None,
                    "abr_kbps": abr_val,
                    "tbr_kbps": abr_val,
                    "est_bytes": est_out,
                    "size_text": f"~{format_bytes(est_out)}" if est_out else "",
                    "detail_text": "1411 kbps PCM • 16-bit 44.1 kHz",
                }
            )

    return options


def extract_subtitle_languages(info: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect real manual and auto-generated subtitle languages."""
    manual = info.get("subtitles") or {}
    auto = info.get("automatic_captions") or {}

    langs: list[dict[str, Any]] = []
    seen: set[str] = set()

    priority = ["en", "en-US", "en-GB", "si", "ta", "hi", "es", "fr", "de", "ja", "ko"]
    ordered_manual = sorted(manual.keys(), key=lambda k: (priority.index(k) if k in priority else 999, k))
    ordered_auto = sorted(auto.keys(), key=lambda k: (priority.index(k) if k in priority else 999, k))

    for code in ordered_manual:
        if code in ("live_chat",) or code in seen:
            continue
        seen.add(code)
        entries = manual.get(code) or []
        name = (entries[0].get("name") if entries and isinstance(entries[0], dict) else None) or code
        langs.append({"code": code, "label": f"{name} ({code})", "auto": False})

    for code in ordered_auto:
        if code in ("live_chat",) or code in seen:
            continue
        # Keep auto captions list compact (English + Sinhala + top languages)
        if not (code.startswith("en") or code in priority or len(langs) < 12):
            continue
        seen.add(code)
        entries = auto.get(code) or []
        name = (entries[0].get("name") if entries and isinstance(entries[0], dict) else None) or code
        langs.append({"code": code, "label": f"{name} ({code}, auto)", "auto": True})

    return langs[:25]


def analyze_url(
    url: str,
    cookies_browser: str = "none",
    cookies_file: str = "",
    fb_cookies_file: str = "",
) -> dict[str, Any]:
    """Inspect a single media URL or playlist using yt-dlp without downloading."""
    clean_url = (url or "").strip()
    if not is_valid_url(clean_url):
        return {"ok": False, "error": "Please enter a valid http:// or https:// link."}

    platform = detect_platform(clean_url)
    cookies = (cookies_browser or "none").lower()
    cookie_opts, source_tag = resolve_cookie_options(
        clean_url,
        cookies_browser=cookies,
        cookies_file=cookies_file,
        fb_cookies_file=fb_cookies_file,
    )
    cache_key = (clean_url, cookies, source_tag)
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _ANALYZE_CACHE.get(cache_key)
        if cached and (now - cached[0]) < _ANALYZE_CACHE_TTL:
            return dict(cached[1], cached=True)

    try:
        yt_dlp = _get_ytdlp()
    except ImportError:
        return {"ok": False, "error": "yt-dlp is not installed. Run Environment Check first."}

    ffmpeg_path, _ = find_ffmpeg()
    explicit_playlist = is_explicit_playlist_url(clean_url)

    def _build_analyze_opts(extra_cookie_opts: dict[str, Any]) -> dict[str, Any]:
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "no_color": True,
            "skip_download": True,
            "extract_flat": "in_playlist" if explicit_playlist else False,
            "noplaylist": not explicit_playlist,
            "ignoreerrors": False,
            "socket_timeout": 10,
            "retries": 1,
            "extractor_retries": 1,
        }
        if ffmpeg_path:
            opts["ffmpeg_location"] = ffmpeg_path
        opts.update(extra_cookie_opts)
        return opts

    info = None
    last_exc: Exception | None = None
    used_source_tag = source_tag
    try:
        with yt_dlp.YoutubeDL(_build_analyze_opts(cookie_opts)) as ydl:
            info = ydl.extract_info(clean_url, download=False)
    except Exception as exc:
        last_exc = exc
        raw_err = str(exc)
        # Fallback 1: On Instagram, if browser cookie extraction failed or anonymous failed and IG session exists, retry with IG session
        ig_status = get_ig_session_status()
        if (
            platform == "Instagram"
            and ig_status["connected"]
            and used_source_tag != "ig_session"
            and (is_cookie_extraction_error(raw_err) or is_instagram_auth_error(raw_err))
        ):
            try:
                used_source_tag = "ig_session"
                with yt_dlp.YoutubeDL(_build_analyze_opts({"cookiefile": ig_status["cookies_file"]})) as ydl:
                    info = ydl.extract_info(clean_url, download=False)
                    last_exc = None
            except Exception as exc2:
                last_exc = exc2
        # Fallback 2: If Windows Chrome/Edge cookie extraction failed, retry once anonymously in case link is public
        elif is_cookie_extraction_error(raw_err) and cookie_opts.get("cookiesfrombrowser"):
            try:
                used_source_tag = "none"
                with yt_dlp.YoutubeDL(_build_analyze_opts({})) as ydl:
                    info = ydl.extract_info(clean_url, download=False)
                    last_exc = None
            except Exception as exc2:
                last_exc = exc2

    if last_exc is not None:
        err_msg = _friendly_ytdlp_error(last_exc, cookies, platform=platform)
        raw_lower = str(last_exc).lower()
        lower_err = err_msg.lower()
        needs_cookies = (
            is_cookie_extraction_error(raw_lower)
            or is_instagram_auth_error(raw_lower)
            or any(kw in lower_err for kw in ("cookie", "login", "sign in", "private", "age", "403"))
        )
        needs_ig_login = platform == "Instagram" and needs_cookies
        return {
            "ok": False,
            "error": err_msg,
            "platform": platform,
            "needs_cookies": needs_cookies,
            "needs_instagram_login": needs_ig_login,
        }

    if not info:
        return {"ok": False, "error": "No media information returned for this URL."}
    is_playlist = info.get("_type") == "playlist" or bool(info.get("entries"))

    if is_playlist:
        raw_entries = [e for e in (info.get("entries") or []) if e]
        entries: list[dict[str, Any]] = []
        first_thumb_url = ""
        for idx, entry in enumerate(raw_entries[:100], start=1):
            entry_url = entry.get("url") or entry.get("webpage_url") or ""
            if entry_url and not entry_url.startswith("http"):
                if platform == "YouTube":
                    entry_url = f"https://www.youtube.com/watch?v={entry_url}"
            thumb = entry.get("thumbnail")
            if not thumb and entry.get("thumbnails"):
                thumb = entry["thumbnails"][-1].get("url")
            if idx == 1 and thumb:
                first_thumb_url = thumb
            entries.append(
                {
                    "index": idx,
                    "id": entry.get("id") or str(idx),
                    "title": entry.get("title") or f"Item {idx}",
                    "url": entry_url,
                    "duration": entry.get("duration"),
                    "duration_text": format_duration(entry.get("duration")),
                    "thumbnail": thumb or "",
                }
            )

        playlist_qualities = [
            {
                "id": pid,
                "label": plabel,
                "kind": "video",
                "height": ph,
                "width": None,
                "fps": None,
                "vcodec": "H.264",
                "acodec": "AAC",
                "vbr_kbps": None,
                "abr_kbps": None,
                "tbr_kbps": None,
                "est_bytes": None,
                "size_text": "",
                "detail_text": "",
            }
            for pid, plabel, ph in (
                ("video_best", "Best Available MP4", 2160),
                ("video_1080", "1080p Full HD MP4", 1080),
                ("video_720", "720p HD MP4", 720),
                ("video_480", "480p SD MP4", 480),
            )
        ] + [
            {
                "id": a["id"],
                "label": a["label"],
                "kind": "audio",
                "height": 0,
                "width": None,
                "fps": None,
                "vcodec": "",
                "acodec": "MP3" if a["id"] == "audio_mp3" else ("PCM" if a["id"] == "audio_wav" else "AAC"),
                "vbr_kbps": None,
                "abr_kbps": 320.0 if a["id"] == "audio_mp3" else (1411.2 if a["id"] == "audio_wav" else None),
                "tbr_kbps": 320.0 if a["id"] == "audio_mp3" else (1411.2 if a["id"] == "audio_wav" else None),
                "est_bytes": None,
                "size_text": "",
                "detail_text": "",
            }
            for a in AUDIO_PRESETS
        ]

        first_thumb = fetch_thumbnail_data_url(first_thumb_url, timeout=2) if first_thumb_url else ""
        if entries and first_thumb:
            entries[0]["thumbnail"] = first_thumb
        result = {
            "ok": True,
            "is_playlist": True,
            "platform": platform,
            "url": clean_url,
            "title": info.get("title") or "Playlist",
            "channel": info.get("uploader") or info.get("channel") or platform,
            "entry_count": len(raw_entries),
            "entries": entries,
            "thumbnail": first_thumb,
            "qualities": playlist_qualities,
            "subtitles": [{"code": "en", "label": "English (en)", "auto": False}],
            "cookie_source": used_source_tag,
        }
        with _CACHE_LOCK:
            if len(_ANALYZE_CACHE) >= _ANALYZE_CACHE_MAX:
                _ANALYZE_CACHE.pop(next(iter(_ANALYZE_CACHE)))
            _ANALYZE_CACHE[cache_key] = (time.monotonic(), result)
        return dict(result)

    thumb_url = info.get("thumbnail")
    if not thumb_url and info.get("thumbnails"):
        thumb_url = info["thumbnails"][-1].get("url")

    # Fetch thumbnail concurrently while building qualities/subtitles; cap wait at 1.2s
    thumb_future = (
        _THUMB_EXECUTOR.submit(fetch_thumbnail_data_url, thumb_url, 3) if thumb_url else None
    )

    qualities = extract_quality_options(info)
    subtitles = extract_subtitle_languages(info)

    vid_width = info.get("width")
    vid_height = info.get("height")
    if not (vid_width and vid_height):
        for q in qualities:
            if q.get("kind") == "video" and q.get("width") and q.get("height"):
                vid_width = q["width"]
                vid_height = q["height"]
                break
    aspect_ratio = (
        round(float(vid_width) / float(vid_height), 4)
        if vid_width and vid_height and float(vid_height) > 0
        else None
    )

    resolved_thumb = thumb_url or ""
    thumb_needs_proxy = False
    if thumb_future is not None:
        try:
            resolved_thumb = thumb_future.result(timeout=1.2)
        except Exception:
            thumb_needs_proxy = bool(thumb_url)

    result = {
        "ok": True,
        "is_playlist": False,
        "platform": platform,
        "id": info.get("id") or "",
        "url": info.get("webpage_url") or clean_url,
        "title": resolve_smart_media_title(info, fallback="Untitled Media"),
        "channel": info.get("uploader") or info.get("channel") or info.get("creator") or platform,
        "duration": info.get("duration"),
        "duration_text": format_duration(info.get("duration")),
        "width": vid_width,
        "height": vid_height,
        "aspect_ratio": aspect_ratio,
        "thumbnail": resolved_thumb,
        "thumbnail_raw": thumb_url or "",
        "thumbnail_needs_proxy": thumb_needs_proxy,
        "qualities": qualities,
        "subtitles": subtitles,
        "cookie_source": used_source_tag,
    }
    with _CACHE_LOCK:
        if len(_ANALYZE_CACHE) >= _ANALYZE_CACHE_MAX:
            _ANALYZE_CACHE.pop(next(iter(_ANALYZE_CACHE)))
        _ANALYZE_CACHE[cache_key] = (time.monotonic(), result)
    return dict(result)
