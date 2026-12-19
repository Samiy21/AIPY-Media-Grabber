"""Transcript extraction (captions + CPU-capped offline faster-whisper) & ranked MD/TXT/CSV exporters."""

from __future__ import annotations

import csv
import gc
import hashlib
import os
import random
import re
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from backend.env_check import find_ffmpeg
from backend.fb_scanner import format_compact_views
from backend.ig_session import (
    get_app_data_dir,
    is_account_rate_limit_or_checkpoint,
    resolve_cookie_options,
)
from backend.utils import clean_subtitle_to_txt, safe_filename

_WHISPER_LOCK = threading.Lock()
_WHISPER_MODELS: dict[tuple[str, int], Any] = {}


def get_whisper_temp_dir() -> Path:
    """Return writable temp directory for transient Whisper audio extraction."""
    path = get_app_data_dir() / "whisper_temp"
    path.mkdir(parents=True, exist_ok=True)
    return path


def resolve_whisper_cpu_threads(cpu_mode: str = "balanced") -> int:
    """Compute safe CPU thread cap so laptop UI & browser stay responsive."""
    total = os.cpu_count() or 4
    mode = (cpu_mode or "balanced").strip().lower()
    if mode == "low":
        return max(2, total // 4)
    if mode == "max":
        return max(2, (total * 3) // 4)
    return max(2, total // 2)


def get_whisper_status(model_name: str = "base") -> dict[str, Any]:
    """Check faster-whisper package availability and whether model weights are cached."""
    name = (model_name or "base").strip().lower()
    if name not in ("tiny", "base", "small"):
        name = "base"
    installed = True
    try:
        import faster_whisper  # type: ignore  # noqa: F401
    except Exception:
        installed = False

    hf_hub = Path.home() / ".cache" / "huggingface" / "hub"
    cached = False
    if hf_hub.is_dir():
        prefix = f"models--Systran--faster-whisper-{name}"
        cached = any(p.is_dir() and p.name.startswith(prefix) for p in hf_hub.iterdir())

    return {
        "installed": installed,
        "model": name,
        "cached": cached,
        "cpu_count": os.cpu_count() or 4,
        "threads_balanced": resolve_whisper_cpu_threads("balanced"),
    }


def _get_whisper_model(model_name: str = "base", cpu_mode: str = "balanced"):
    """Load and cache at most ONE CPU int8 faster-whisper model to prevent unbounded RAM growth."""
    name = (model_name or "base").strip().lower()
    if name not in ("tiny", "base", "small"):
        name = "base"
    threads = resolve_whisper_cpu_threads(cpu_mode)
    key = (name, threads)
    with _WHISPER_LOCK:
        if key in _WHISPER_MODELS:
            return _WHISPER_MODELS[key]
        if _WHISPER_MODELS:
            _WHISPER_MODELS.clear()
            gc.collect()
        from faster_whisper import WhisperModel  # type: ignore

        model = WhisperModel(name, device="cpu", compute_type="int8", cpu_threads=threads)
        _WHISPER_MODELS[key] = model
        return model


def download_whisper_model(model_name: str = "base", cpu_mode: str = "balanced") -> dict[str, Any]:
    """Pre-download / warm Whisper weights so first transcription starts instantly."""
    try:
        _get_whisper_model(model_name=model_name, cpu_mode=cpu_mode)
        return {"ok": True, "status": get_whisper_status(model_name)}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "status": get_whisper_status(model_name)}


def _get_ytdlp():
    import yt_dlp  # type: ignore

    return yt_dlp


def _format_srt_ts(seconds: float) -> str:
    ms_total = max(0, int(round(seconds * 1000)))
    hrs, rem = divmod(ms_total, 3_600_000)
    mins, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{ms:03d}"


def segments_to_srt(segments: list[dict[str, Any]]) -> str:
    """Convert Whisper segment dicts to standard SRT text."""
    lines: list[str] = []
    for idx, seg in enumerate(segments or [], start=1):
        txt = str(seg.get("text") or "").strip()
        if not txt:
            continue
        start = _format_srt_ts(float(seg.get("start") or 0.0))
        end = _format_srt_ts(float(seg.get("end") or 0.0))
        lines.extend([str(idx), f"{start} --> {end}", txt, ""])
    return "\n".join(lines).strip()


def extract_hook_line(text: str, max_words: int = 18) -> str:
    """Return opening hook snippet (first ~18 words) for creator script analysis."""
    cleaned = re.sub(r"\[?\b\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d{1,3})?\]?\s*", "", (text or "").strip())
    words = cleaned.split()
    if not words:
        return ""
    snippet = " ".join(words[:max_words])
    return f"{snippet}..." if len(words) > max_words else snippet


_PLACEHOLDER_TITLE_RE = re.compile(
    r"^(?:reel\s*#?\s*\d+|ig\s+reel\s+\S+|facebook|instagram|video\s+by\s+.+|untitled)$",
    re.IGNORECASE,
)


def _is_placeholder_title(title: str) -> bool:
    t = (title or "").strip()
    return not t or bool(_PLACEHOLDER_TITLE_RE.match(t))


def _extract_meta_from_ytdlp_info(info: dict[str, Any] | None) -> dict[str, Any]:
    """Pull real caption, title, posted_at, likes, and comments_count from yt-dlp info dict."""
    if not isinstance(info, dict):
        return {}
    meta: dict[str, Any] = {}
    desc = str(info.get("description") or "").strip()
    raw_title = str(info.get("title") or "").strip()

    if desc:
        meta["caption"] = desc
        first_line = next((ln.strip() for ln in desc.splitlines() if ln.strip()), "")
        if first_line:
            meta["title"] = first_line[:120]
    if "title" not in meta and raw_title and not _is_placeholder_title(raw_title):
        meta["title"] = raw_title[:120]

    ts = info.get("timestamp")
    if ts:
        try:
            meta["posted_at"] = datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M")
        except Exception:
            pass
    if "posted_at" not in meta:
        ud = str(info.get("upload_date") or "").strip()
        if len(ud) == 8 and ud.isdigit():
            meta["posted_at"] = f"{ud[:4]}-{ud[4:6]}-{ud[6:8]}"

    like_cnt = info.get("like_count")
    if isinstance(like_cnt, (int, float)) and like_cnt >= 0:
        meta["likes"] = int(like_cnt)
        meta["likes_text"] = format_compact_views(int(like_cnt))

    cmt_cnt = info.get("comment_count")
    if isinstance(cmt_cnt, (int, float)) and cmt_cnt >= 0:
        meta["comments_count"] = int(cmt_cnt)

    return meta


def _try_ytdlp_captions(url: str, tmp_dir: Path, cookie_opts: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Attempt fast caption/subtitle extraction via yt-dlp without downloading video."""
    yt_dlp = _get_ytdlp()
    outtmpl = str(tmp_dir / "cap.%(ext)s")
    opts: dict[str, Any] = {
        "skip_download": True,
        "writesubtitles": True,
        "writeautomaticsub": True,
        "subtitlesformat": "vtt/srt/best",
        "outtmpl": outtmpl,
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 20,
    }
    opts.update(cookie_opts)
    info: dict[str, Any] | None = None
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
    except Exception:
        return "", {}

    meta = _extract_meta_from_ytdlp_info(info)
    for ext in (".vtt", ".srt", ".ass", ".ttml"):
        for sub_file in sorted(tmp_dir.glob(f"*{ext}")):
            try:
                raw = sub_file.read_text(encoding="utf-8", errors="replace")
                cleaned = clean_subtitle_to_txt(raw).strip()
                if cleaned:
                    return cleaned, meta
            except Exception:
                pass
    return "", meta


def _try_whisper_audio_transcribe(
    url: str,
    work_dir: Path,
    cookie_opts: dict[str, Any],
    model_name: str = "base",
    language: str = "en",
    cpu_mode: str = "balanced",
    on_status: Callable[[str], None] | None = None,
    on_segment: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[str, list[dict[str, Any]], str, dict[str, Any]]:
    """Download lightweight audio stream and transcribe offline with faster-whisper."""
    yt_dlp = _get_ytdlp()
    ffmpeg_path, _ = find_ffmpeg()
    outtmpl = str(work_dir / "audio.%(ext)s")
    opts: dict[str, Any] = {
        "format": "ba/b",
        "outtmpl": outtmpl,
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 25,
    }
    if ffmpeg_path:
        opts["ffmpeg_location"] = ffmpeg_path
    opts.update(cookie_opts)

    if on_status:
        on_status("Downloading audio stream...")
    info: dict[str, Any] | None = None
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
    except Exception as exc:
        return "", [], f"Audio download failed: {exc}", {}

    meta = _extract_meta_from_ytdlp_info(info)
    audio_files = [
        p
        for p in sorted(work_dir.iterdir())
        if p.is_file() and not p.name.endswith(".part") and p.suffix.lower() not in (".vtt", ".srt", ".tmp")
    ]
    if not audio_files:
        return "", [], "No audio stream found.", meta

    audio_path = audio_files[0]
    try:
        if on_status:
            on_status(f"Loading Whisper ({model_name}) & transcribing...")
        model = _get_whisper_model(model_name=model_name, cpu_mode=cpu_mode)
        lang_arg = None if not language or language == "auto" else language
        raw_segments, _info = model.transcribe(
            str(audio_path),
            language=lang_arg,
            beam_size=1,
            vad_filter=True,
        )
        segs: list[dict[str, Any]] = []
        lines: list[str] = []
        for seg in raw_segments:
            txt = getattr(seg, "text", "").strip()
            if not txt:
                continue
            s_sec = round(float(getattr(seg, "start", 0.0)), 2)
            e_sec = round(float(getattr(seg, "end", 0.0)), 2)
            lines.append(txt)
            seg_obj = {
                "start": s_sec,
                "end": e_sec,
                "text": txt,
            }
            segs.append(seg_obj)
            if on_segment:
                mm, ss = divmod(max(0, int(s_sec)), 60)
                try:
                    on_segment(
                        {
                            "start": s_sec,
                            "end": e_sec,
                            "text": txt,
                            "formatted": f"[{mm:02d}:{ss:02d}] {txt}",
                        }
                    )
                except Exception:
                    pass
        transcript = " ".join(lines).strip()
        if not transcript:
            return "", [], "No spoken audio detected.", meta
        return transcript, segs, "", meta
    except Exception as exc:
        return "", [], f"Whisper transcription failed: {exc}", meta


def extract_reel_transcript(
    url: str,
    cookies_browser: str = "none",
    cookies_file: str = "",
    fb_cookies_file: str = "",
    use_whisper: bool = True,
    model_name: str = "base",
    language: str = "en",
    cpu_mode: str = "balanced",
    keep_audio: bool = False,
    audio_cache_dir: str | Path | None = None,
    on_status: Callable[[str], None] | None = None,
    on_segment: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Extract transcript for a single Reel using captions first, then Whisper fallback with temp cleanup."""
    cookie_opts, _ = resolve_cookie_options(
        url,
        cookies_browser=cookies_browser,
        cookies_file=cookies_file,
        fb_cookies_file=fb_cookies_file,
    )

    temp_root = get_whisper_temp_dir()
    job_dir = temp_root / f"job_{int(time.time() * 1000)}_{threading.get_ident()}"
    job_dir.mkdir(parents=True, exist_ok=True)
    try:
        if on_status:
            on_status("Checking platform captions...")
        caption_text, cap_meta = _try_ytdlp_captions(url, job_dir, cookie_opts)
        if caption_text:
            return {
                "ok": True,
                "text": caption_text,
                "segments": [],
                "srt": "",
                "hook": extract_hook_line(caption_text),
                "source": "Captions",
                "meta": cap_meta,
            }

        if not use_whisper:
            return {
                "ok": False,
                "text": "",
                "segments": [],
                "srt": "",
                "hook": "",
                "source": "None",
                "error": "No captions available.",
                "meta": cap_meta,
            }

        whisper_text, segs, err, whisper_meta = _try_whisper_audio_transcribe(
            url,
            job_dir,
            cookie_opts,
            model_name=model_name,
            language=language,
            cpu_mode=cpu_mode,
            on_status=on_status,
            on_segment=on_segment,
        )
        merged_meta = dict(cap_meta)
        merged_meta.update({k: v for k, v in whisper_meta.items() if v not in ("", None)})
        if keep_audio and audio_cache_dir:
            dst_dir = Path(audio_cache_dir)
            dst_dir.mkdir(parents=True, exist_ok=True)
            url_hash = hashlib.sha1(url.encode("utf-8")).hexdigest()[:10]
            for af in job_dir.iterdir():
                if af.is_file() and af.suffix.lower() in (".m4a", ".mp3", ".webm", ".opus", ".wav", ".mp4"):
                    shutil.copy2(af, dst_dir / f"reel_{url_hash}{af.suffix}")

        if whisper_text:
            return {
                "ok": True,
                "text": whisper_text,
                "segments": segs,
                "srt": segments_to_srt(segs),
                "hook": extract_hook_line(whisper_text),
                "source": f"Whisper ({model_name})",
                "meta": merged_meta,
            }
        return {
            "ok": False,
            "text": "",
            "segments": [],
            "srt": "",
            "hook": "",
            "source": "None",
            "error": err or "Transcript unavailable.",
            "meta": merged_meta,
        }
    finally:
        # Auto-delete transient extracted audio immediately after transcription
        shutil.rmtree(job_dir, ignore_errors=True)


def rank_reels_by_views(items: list[dict[str, Any]], descending: bool = True) -> list[dict[str, Any]]:
    """Sort Reel dicts by numeric view count cleanly."""
    return sorted(
        list(items or []),
        key=lambda item: (int(item.get("views") or 0), -int(item.get("order") or 0)),
        reverse=descending,
    )


def compute_median_views(entries: list[dict[str, Any]]) -> float:
    """Compute median positive view count across reels as a robust outlier baseline."""
    vals = sorted(int(e.get("views") or 0) for e in (entries or []) if int(e.get("views") or 0) > 0)
    if not vals:
        return 0.0
    mid = len(vals) // 2
    if len(vals) % 2 == 1:
        return float(vals[mid])
    return (vals[mid - 1] + vals[mid]) / 2.0


def format_outlier_multiplier(views: int, median_views: float) -> str:
    """Format views-to-median multiplier such as '6.4x' (empty if baseline unavailable)."""
    if median_views <= 0 or views <= 0:
        return ""
    mult = views / median_views
    if mult >= 10:
        return f"{mult:.0f}x"
    return f"{mult:.1f}x"


def format_ranked_markdown(
    page_name: str,
    page_url: str,
    entries: list[dict[str, Any]],
) -> str:
    """Format ranked Reel transcripts & metadata cleanly as structured Markdown."""
    clean_name = (page_name or "Reels Page").strip()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    total_views = sum(int(e.get("views") or 0) for e in entries)
    median_views = compute_median_views(entries)

    lines: list[str] = [
        f"# {clean_name} — Ranked Reels Transcripts",
        "",
        f"- **Source Page:** {page_url}",
        f"- **Generated:** {now_str}",
        f"- **Total Reels Exported:** {len(entries)}",
        f"- **Combined Views:** {format_compact_views(total_views)} ({total_views:,})",
        f"- **Median Baseline Views:** {format_compact_views(int(median_views))} ({int(median_views):,})",
        "- **Order:** Highest Views First",
        "",
        "## Overview Ranking",
        "",
        "| Rank | Views | Outlier | Title | Source |",
        "| --- | --- | --- | --- | --- |",
    ]

    for idx, entry in enumerate(entries, start=1):
        views_int = int(entry.get("views") or 0)
        views_compact = entry.get("views_text") or format_compact_views(views_int)
        outlier_str = format_outlier_multiplier(views_int, median_views) or "—"
        title = str(entry.get("title") or f"Reel {entry.get('id', idx)}").replace("|", "\\|").strip()
        src = str(entry.get("transcript_source") or "Unavailable")
        lines.append(f"| #{idx} | {views_compact} ({views_int:,}) | {outlier_str} | {title} | {src} |")

    lines.extend(["", "---", ""])

    for idx, entry in enumerate(entries, start=1):
        views_int = int(entry.get("views") or 0)
        views_compact = entry.get("views_text") or format_compact_views(views_int)
        outlier_str = format_outlier_multiplier(views_int, median_views)
        title = str(entry.get("title") or f"Reel {entry.get('id', idx)}").strip()
        url = str(entry.get("url") or "").strip()
        src = str(entry.get("transcript_source") or "Unavailable")
        body = str(entry.get("transcript") or "").strip()
        caption = str(entry.get("caption") or "").strip()
        posted = str(entry.get("posted_at") or "").strip()
        likes = str(entry.get("likes_text") or "").strip()
        comments_cnt = entry.get("comments_count")
        hook = str(entry.get("hook") or extract_hook_line(body)).strip()
        err = str(entry.get("error") or "").strip()

        lines.extend(
            [
                f"## #{idx} — {title}",
                "",
                f"- **Views:** {views_compact} ({views_int:,}){f' • **{outlier_str} median**' if outlier_str else ''}",
                f"- **URL:** {url}",
                f"- **Transcript Source:** {src}",
            ]
        )
        if posted:
            lines.append(f"- **Posted:** {posted}")
        if likes:
            lines.append(f"- **Likes:** {likes}")
        if comments_cnt not in (None, "", 0):
            lines.append(f"- **Comments:** {comments_cnt}")
        if hook:
            lines.append(f"- **Opening Hook:** {hook}")
        lines.append("")

        if caption and caption != title:
            lines.extend(["**Caption:**", "", f"> {caption}", ""])

        if body:
            lines.extend(["**Transcript:**", "", body])
        else:
            lines.append(f"_No transcript available{f' ({err})' if err else ''}._")
        lines.extend(["", "---", ""])

    return "\n".join(lines).rstrip() + "\n"


def _run_batch_transcripts(
    ranked: list[dict[str, Any]],
    cookies_browser: str,
    cookies_file: str,
    fb_cookies_file: str,
    use_whisper: bool,
    model_name: str,
    cpu_mode: str,
    cancel: threading.Event,
    on_progress: Callable[[dict[str, Any]], None] | None,
) -> tuple[list[dict[str, Any]], int]:
    """Process each reel sequentially with live per-reel status updates and cached edit reuse."""
    results: list[dict[str, Any]] = []
    total = len(ranked)
    ok_count = 0
    network_fetches = 0

    for idx, item in enumerate(ranked, start=1):
        if cancel.is_set():
            break

        rid = str(item.get("id") or idx)
        title = str(item.get("title") or f"Reel {rid}")
        existing_tr = str(item.get("transcript") or "").strip()

        if on_progress:
            on_progress(
                {
                    "running": True,
                    "current": idx,
                    "total": total,
                    "reel_id": rid,
                    "title": title,
                    "item_status": "running",
                    "status": f"Processing {idx}/{total}: {title[:44]}",
                }
            )

        if existing_tr:
            ok_count += 1
            enriched = dict(item)
            enriched["transcript"] = existing_tr
            enriched["transcript_source"] = item.get("transcript_source") or "Edited / Cached"
            enriched["hook"] = extract_hook_line(existing_tr)
            enriched["error"] = ""
            results.append(enriched)
            if on_progress:
                on_progress(
                    {
                        "running": True,
                        "current": idx,
                        "total": total,
                        "reel_id": rid,
                        "title": title,
                        "item_status": "done",
                        "source": enriched["transcript_source"],
                        "live_line": f"[00:00] {enriched['hook']}" if enriched["hook"] else "",
                        "status": f"Cached {idx}/{total}: {title[:44]}",
                    }
                )
            continue

        def _emit_step_status(step_msg: str) -> None:
            if on_progress:
                on_progress(
                    {
                        "running": True,
                        "current": idx,
                        "total": total,
                        "reel_id": rid,
                        "title": title,
                        "item_status": "running",
                        "phase_msg": step_msg,
                        "status": f"Processing {idx}/{total}: {title[:44]}",
                    }
                )

        def _emit_live_seg(seg_info: dict[str, Any]) -> None:
            if on_progress:
                on_progress(
                    {
                        "running": True,
                        "current": idx,
                        "total": total,
                        "reel_id": rid,
                        "title": title,
                        "item_status": "running",
                        "phase_msg": "Whisper AI listening...",
                        "live_line": seg_info.get("formatted", ""),
                        "status": f"Transcribing {idx}/{total}: {title[:44]}",
                    }
                )

        tr = extract_reel_transcript(
            item["url"],
            cookies_browser=cookies_browser,
            cookies_file=cookies_file,
            fb_cookies_file=fb_cookies_file,
            use_whisper=use_whisper,
            model_name=model_name,
            language="en",
            cpu_mode=cpu_mode,
            on_status=_emit_step_status,
            on_segment=_emit_live_seg,
        )
        if tr.get("ok"):
            ok_count += 1

        enriched = dict(item)
        meta = tr.get("meta") if isinstance(tr.get("meta"), dict) else {}
        if meta:
            if meta.get("caption") and not str(enriched.get("caption") or "").strip():
                enriched["caption"] = meta["caption"]
            if meta.get("title") and _is_placeholder_title(str(enriched.get("title") or "")):
                enriched["title"] = meta["title"]
                title = meta["title"]
            if meta.get("posted_at") and not str(enriched.get("posted_at") or "").strip():
                enriched["posted_at"] = meta["posted_at"]
            if meta.get("likes") is not None and not enriched.get("likes"):
                enriched["likes"] = meta["likes"]
                enriched["likes_text"] = meta.get("likes_text") or format_compact_views(int(meta["likes"]))
            if meta.get("comments_count") is not None and not enriched.get("comments_count"):
                enriched["comments_count"] = meta["comments_count"]
        enriched["transcript"] = tr.get("text", "")
        enriched["transcript_source"] = tr.get("source", "None")
        enriched["transcript_segments"] = tr.get("segments", [])
        enriched["hook"] = tr.get("hook", "")
        enriched["error"] = tr.get("error", "")
        results.append(enriched)

        if on_progress:
            hook_preview = str(tr.get("hook") or "").strip()
            on_progress(
                {
                    "running": True,
                    "current": idx,
                    "total": total,
                    "reel_id": rid,
                    "title": title,
                    "item_status": "done" if tr.get("ok") else "error",
                    "source": tr.get("source", "None"),
                    "error": tr.get("error", ""),
                    "live_line": f"[00:00] {hook_preview}" if hook_preview else "",
                    "status": f"{'Done' if tr.get('ok') else 'Skipped'} {idx}/{total}: {title[:44]}",
                }
            )

        network_fetches += 1
        err_txt = str(tr.get("error") or "")
        if not tr.get("ok") and is_account_rate_limit_or_checkpoint(err_txt):
            if on_progress:
                on_progress(
                    {
                        "running": False,
                        "current": idx,
                        "total": total,
                        "reel_id": rid,
                        "title": title,
                        "item_status": "error",
                        "rate_limited": True,
                        "error": "Account safety shield paused export (platform rate-limit detected).",
                        "status": f"Paused at {idx}/{total} to protect your account (rate-limit detected).",
                    }
                )
            break

        if idx < total and not cancel.is_set():
            # Account Safety Shield: human jitter between network fetches + breathing pause every 12 reels
            pause_sec = random.uniform(7.0, 10.0) if (network_fetches % 12 == 0) else random.uniform(1.6, 3.0)
            if on_progress:
                on_progress(
                    {
                        "running": True,
                        "current": idx,
                        "total": total,
                        "phase_msg": f"Safe pace cooldown ({pause_sec:.1f}s)...",
                        "status": f"Safe pace cooldown ({pause_sec:.1f}s) before reel {idx + 1}/{total}",
                    }
                )
            cancel.wait(timeout=pause_sec)

    return results, ok_count


def export_ranked_transcripts_md(
    page_name: str,
    page_url: str,
    items: list[dict[str, Any]],
    output_dir: str | Path,
    cookies_browser: str = "none",
    cookies_file: str = "",
    fb_cookies_file: str = "",
    use_whisper: bool = True,
    model_name: str = "base",
    cpu_mode: str = "balanced",
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Extract transcripts for ranked Reels and save a single Markdown report ordered by views."""
    ranked = rank_reels_by_views(items, descending=True)
    if not ranked:
        return {"ok": False, "error": "No Reels selected to export."}

    out_root = Path(output_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    cancel = cancel_event or threading.Event()

    results, ok_count = _run_batch_transcripts(
        ranked,
        cookies_browser=cookies_browser,
        cookies_file=cookies_file,
        fb_cookies_file=fb_cookies_file,
        use_whisper=use_whisper,
        model_name=model_name,
        cpu_mode=cpu_mode,
        cancel=cancel,
        on_progress=on_progress,
    )

    if cancel.is_set() and not results:
        return {"ok": False, "cancelled": True, "error": "Export cancelled."}

    slug = safe_filename(page_name or "reels_page", max_len=60)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    md_path = out_root / f"{slug}_reels_ranked_{stamp}.md"
    md_content = format_ranked_markdown(page_name, page_url, results)
    md_path.write_text(md_content, encoding="utf-8")

    return {
        "ok": True,
        "cancelled": cancel.is_set(),
        "file_path": str(md_path),
        "exported_count": len(results),
        "transcribed_count": ok_count,
        "items": results,
    }


def export_ranked_csv(
    page_name: str,
    page_url: str,
    items: list[dict[str, Any]],
    output_dir: str | Path,
    cookies_browser: str = "none",
    cookies_file: str = "",
    fb_cookies_file: str = "",
    use_whisper: bool = True,
    model_name: str = "base",
    cpu_mode: str = "balanced",
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Export ranked Reels metadata, hooks, and transcripts to a UTF-8 CSV for Excel/Sheets."""
    ranked = rank_reels_by_views(items, descending=True)
    if not ranked:
        return {"ok": False, "error": "No Reels selected to export."}

    out_root = Path(output_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    cancel = cancel_event or threading.Event()

    results, ok_count = _run_batch_transcripts(
        ranked,
        cookies_browser=cookies_browser,
        cookies_file=cookies_file,
        fb_cookies_file=fb_cookies_file,
        use_whisper=use_whisper,
        model_name=model_name,
        cpu_mode=cpu_mode,
        cancel=cancel,
        on_progress=on_progress,
    )
    if cancel.is_set() and not results:
        return {"ok": False, "cancelled": True, "error": "Export cancelled."}

    slug = safe_filename(page_name or "reels_page", max_len=60)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_path = out_root / f"{slug}_reels_ranked_{stamp}.csv"

    median_views = compute_median_views(results)
    with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(
            [
                "Rank",
                "Views",
                "Views Text",
                "Outlier",
                "Likes",
                "Comments",
                "Posted",
                "Title",
                "Caption",
                "Opening Hook",
                "Transcript",
                "Source",
                "URL",
            ]
        )
        def _csv_safe(val: Any) -> str:
            s = str(val if val is not None else "")
            if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
                return f"'{s}"
            return s

        for idx, entry in enumerate(results, start=1):
            v_int = int(entry.get("views") or 0)
            writer.writerow(
                [
                    idx,
                    v_int,
                    _csv_safe(entry.get("views_text") or "0"),
                    _csv_safe(format_outlier_multiplier(v_int, median_views)),
                    _csv_safe(entry.get("likes_text") or entry.get("likes") or ""),
                    _csv_safe(entry.get("comments_count") or ""),
                    _csv_safe(entry.get("posted_at") or ""),
                    _csv_safe(entry.get("title") or ""),
                    _csv_safe(entry.get("caption") or ""),
                    _csv_safe(entry.get("hook") or ""),
                    _csv_safe(entry.get("transcript") or ""),
                    _csv_safe(entry.get("transcript_source") or ""),
                    _csv_safe(entry.get("url") or ""),
                ]
            )

    return {
        "ok": True,
        "cancelled": cancel.is_set(),
        "file_path": str(csv_path),
        "exported_count": len(results),
        "transcribed_count": ok_count,
        "items": results,
    }


def export_individual_transcripts_txt(
    items: list[dict[str, Any]],
    output_dir: str | Path,
    cookies_browser: str = "none",
    cookies_file: str = "",
    fb_cookies_file: str = "",
    use_whisper: bool = True,
    model_name: str = "base",
    cpu_mode: str = "balanced",
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Extract and save individual .txt transcript files for selected Reels."""
    ranked = rank_reels_by_views(items, descending=True)
    if not ranked:
        return {"ok": False, "error": "No Reels selected."}

    out_root = Path(output_dir) / "Transcripts"
    out_root.mkdir(parents=True, exist_ok=True)
    cancel = cancel_event or threading.Event()

    results, ok_count = _run_batch_transcripts(
        ranked,
        cookies_browser=cookies_browser,
        cookies_file=cookies_file,
        fb_cookies_file=fb_cookies_file,
        use_whisper=use_whisper,
        model_name=model_name,
        cpu_mode=cpu_mode,
        cancel=cancel,
        on_progress=on_progress,
    )

    saved_files: list[str] = []
    for idx, item in enumerate(results, start=1):
        txt_body = str(item.get("transcript") or "").strip()
        if not txt_body:
            continue
        rid = safe_filename(str(item.get("id") or idx), max_len=24)
        title = str(item.get("title") or f"Reel {rid}")
        stem = safe_filename(title, max_len=70)
        txt_path = out_root / f"{idx:02d}_{stem} [{rid}].txt"
        header = (
            f"{title}\n"
            f"Views: {item.get('views_text', '0')}\n"
            f"URL: {item.get('url', '')}\n"
            f"Source: {item.get('transcript_source', '')}\n\n"
        )
        txt_path.write_text(header + txt_body + "\n", encoding="utf-8")
        saved_files.append(str(txt_path))

    return {
        "ok": len(saved_files) > 0,
        "cancelled": cancel.is_set(),
        "output_dir": str(out_root),
        "files": saved_files,
        "saved_count": len(saved_files),
        "total_attempted": len(results),
        "items": results,
    }
