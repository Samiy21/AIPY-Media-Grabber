"""Multi-threaded download queue manager with trim, subtitles, cancel, and retry."""

from __future__ import annotations

import os
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from backend.env_check import find_ffmpeg, find_ffprobe
from backend.ig_session import (
    get_ig_session_status,
    is_cookie_extraction_error,
    is_instagram_auth_error,
    resolve_cookie_options,
)
from backend.storage import StorageManager
from backend.utils import (
    clean_subtitle_to_txt,
    detect_platform,
    format_bytes,
    format_duration,
    format_eta,
    format_speed,
    is_valid_url,
    resolve_smart_media_title,
    safe_filename,
    validate_trim_range,
)


class DownloadCancelledError(Exception):
    """Raised inside yt-dlp progress hook when a user cancels a job."""


PRESET_LABELS = {
    "video_best": "Best MP4",
    "video_2160": "4K MP4",
    "video_1440": "2K MP4",
    "video_1080": "1080p MP4",
    "video_720": "720p MP4",
    "video_480": "480p MP4",
    "video_360": "360p MP4",
    "audio_mp3": "MP3 320k",
    "audio_m4a": "M4A Audio",
    "audio_wav": "WAV Audio",
    "subs_only": "Subtitles",
}


def build_format_selector(preset: str) -> tuple[str, dict[str, Any]]:
    """Build yt-dlp format selector prioritizing H.264 (avc1) + m4a for MP4 compatibility."""
    height_map = {
        "video_2160": 2160,
        "video_1440": 1440,
        "video_1080": 1080,
        "video_720": 720,
        "video_480": 480,
        "video_360": 360,
    }
    if preset == "video_best":
        fmt = (
            "bv*[vcodec^=avc1]+ba[ext=m4a]/"
            "bv*[ext=mp4]+ba[ext=m4a]/"
            "bv*+ba/b[ext=mp4]/b"
        )
        return fmt, {"kind": "video"}

    if preset in height_map:
        h = height_map[preset]
        fmt = (
            f"bv*[height<={h}][vcodec^=avc1]+ba[ext=m4a]/"
            f"bv*[height<={h}][ext=mp4]+ba[ext=m4a]/"
            f"bv*[height<={h}]+ba/"
            f"b[height<={h}]/b"
        )
        return fmt, {"kind": "video"}

    if preset == "audio_mp3":
        return "ba/b", {"kind": "audio", "codec": "mp3", "quality": "320"}
    if preset == "audio_m4a":
        return "ba[ext=m4a]/ba/b", {"kind": "audio", "codec": "m4a", "quality": "0"}
    if preset == "audio_wav":
        return "ba/b", {"kind": "audio", "codec": "wav", "quality": "0"}
    if preset == "subs_only":
        return "ba/b", {"kind": "subs_only"}

    return "bv*[vcodec^=avc1]+ba[ext=m4a]/bv*+ba/b", {"kind": "video"}


def _probe_duration_seconds(file_path: str | Path, ffmpeg_path: str | None) -> float | None:
    """Inspect media file duration with ffprobe if available."""
    ffprobe = find_ffprobe(ffmpeg_path)
    if not ffprobe:
        return None
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    try:
        proc = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(file_path),
            ],
            capture_output=True,
            text=True,
            timeout=10,
            **flags,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return float(proc.stdout.strip())
    except Exception:
        pass
    return None


def _ffmpeg_trim_file(
    src_path: Path,
    start_sec: float | None,
    end_sec: float | None,
    ffmpeg_path: str,
    is_audio: bool,
) -> Path:
    """Fallback FFmpeg post-trim supporting From-only, To-only, or From-To."""
    tmp_path = src_path.with_name(f"{src_path.stem}_trimming{src_path.suffix}")
    cmd = [ffmpeg_path, "-y"]
    if start_sec is not None and start_sec > 0:
        cmd.extend(["-ss", f"{start_sec:.3f}"])
    cmd.extend(["-i", str(src_path)])
    if end_sec is not None:
        duration = max(0.2, end_sec - (start_sec or 0.0))
        cmd.extend(["-t", f"{duration:.3f}"])

    if is_audio:
        ext = src_path.suffix.lower()
        if ext == ".mp3":
            cmd.extend(["-c:a", "libmp3lame", "-b:a", "320k"])
        elif ext == ".wav":
            cmd.extend(["-c:a", "pcm_s16le"])
        else:
            cmd.extend(["-c:a", "aac", "-b:a", "192k"])
    else:
        cmd.extend(
            [
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "18",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-movflags",
                "+faststart",
            ]
        )

    cmd.append(str(tmp_path))
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600, **flags)
    if proc.returncode != 0 or not tmp_path.is_file():
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise RuntimeError(proc.stderr.strip() or "FFmpeg trim fallback failed")

    src_path.unlink(missing_ok=True)
    tmp_path.replace(src_path)
    return src_path


@dataclass
class DownloadJob:
    job_id: str
    url: str
    title: str
    platform: str
    thumbnail: str
    format_preset: str
    cookies_browser: str
    trim_start: str
    trim_end: str
    subtitle_mode: str  # none | srt | txt | both
    subtitle_lang: str
    output_dir: str
    cookies_file: str = ""
    status: str = "queued"  # queued | downloading | processing | done | cancelled | error
    phase: str = "queued"  # queued | fetching | downloading | merging | done | cancelled | error
    phase_step: int = 0  # 0..4
    progress: float = 0.0
    speed_text: str = "--"
    eta_text: str = "--"
    size_text: str = "--"
    status_detail: str = "Queued"
    output_path: str = ""
    subtitle_path: str = ""
    error_message: str = ""
    needs_cookies: bool = False
    needs_instagram_login: bool = False
    duration_text: str = "--:--"
    aspect_ratio: float | None = None
    created_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "url": self.url,
            "title": self.title,
            "platform": self.platform,
            "thumbnail": self.thumbnail,
            "format_preset": self.format_preset,
            "format_label": PRESET_LABELS.get(self.format_preset, self.format_preset),
            "cookies_browser": self.cookies_browser,
            "cookies_file": self.cookies_file,
            "trim_start": self.trim_start,
            "trim_end": self.trim_end,
            "subtitle_mode": self.subtitle_mode,
            "subtitle_lang": self.subtitle_lang,
            "output_dir": self.output_dir,
            "status": self.status,
            "phase": self.phase,
            "phase_step": self.phase_step,
            "progress": round(self.progress, 1),
            "speed_text": self.speed_text,
            "eta_text": self.eta_text,
            "size_text": self.size_text,
            "status_detail": self.status_detail,
            "output_path": self.output_path,
            "subtitle_path": self.subtitle_path,
            "error_message": self.error_message,
            "needs_cookies": self.needs_cookies,
            "needs_instagram_login": self.needs_instagram_login,
            "duration_text": self.duration_text,
            "aspect_ratio": self.aspect_ratio,
            "created_at": self.created_at,
        }


class QueueManager:
    """Manages multi-item download queue and worker thread pool."""

    def __init__(
        self,
        storage: StorageManager,
        on_update: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.storage = storage
        self.on_update = on_update
        self._lock = threading.Lock()
        self._emit_lock = threading.Lock()
        self._conc_cond = threading.Condition()
        self._active_count = 0
        self._active_meta_social = 0
        self._max_concurrent = max(1, min(3, int(storage.get_settings().get("max_concurrent", 2))))
        self._jobs: dict[str, DownloadJob] = {}
        self._order: list[str] = []
        self._executor = ThreadPoolExecutor(max_workers=3, thread_name_prefix="grabber")
        self._last_emit: dict[str, float] = {}
        self._last_phase: dict[str, str] = {}
        self._shutting_down = False

    def set_max_concurrent(self, value: int) -> None:
        with self._conc_cond:
            self._max_concurrent = max(1, min(3, int(value)))
            self._conc_cond.notify_all()

    def _emit(self, job: DownloadJob, force: bool = False) -> None:
        if not self.on_update or self._shutting_down:
            return
        with self._emit_lock:
            now = time.monotonic()
            phase_changed = self._last_phase.get(job.job_id) != job.phase
            if not force and not phase_changed and now - self._last_emit.get(job.job_id, 0.0) < 0.05:
                return
            self._last_emit[job.job_id] = now
            self._last_phase[job.job_id] = job.phase
        try:
            self.on_update(job.to_dict())
        except Exception:
            pass

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._jobs[jid].to_dict() for jid in reversed(self._order) if jid in self._jobs]

    def enqueue(self, payload: dict[str, Any]) -> dict[str, Any]:
        url = (payload.get("url") or "").strip()
        if not is_valid_url(url):
            return {"ok": False, "error": "Invalid URL provided."}

        trim_start = (payload.get("trim_start") or "").strip()
        trim_end = (payload.get("trim_end") or "").strip()
        try:
            validate_trim_range(trim_start, trim_end)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}

        settings = self.storage.get_settings()
        output_dir = (payload.get("output_dir") or settings["output_dir"]).strip()
        Path(output_dir).mkdir(parents=True, exist_ok=True)

        preset = payload.get("format_preset") or settings.get("default_format") or "video_1080"
        subtitle_mode = (payload.get("subtitle_mode") or "none").lower()
        if preset == "subs_only" and subtitle_mode == "none":
            subtitle_mode = "txt"

        raw_ar = payload.get("aspect_ratio")
        try:
            aspect_ratio = float(raw_ar) if raw_ar else None
        except (TypeError, ValueError):
            aspect_ratio = None

        job = DownloadJob(
            job_id=uuid.uuid4().hex[:10],
            url=url,
            title=(payload.get("title") or "").strip() or url,
            platform=payload.get("platform") or detect_platform(url),
            thumbnail=payload.get("thumbnail") or "",
            format_preset=preset,
            cookies_browser=(payload.get("cookies_browser") or settings.get("cookies_browser") or "none").lower(),
            cookies_file=(payload.get("cookies_file") or settings.get("cookies_file") or "").strip(),
            trim_start=trim_start,
            trim_end=trim_end,
            subtitle_mode=subtitle_mode,
            subtitle_lang=(payload.get("subtitle_lang") or "en").strip() or "en",
            output_dir=output_dir,
            duration_text=payload.get("duration_text") or "--:--",
            aspect_ratio=aspect_ratio,
        )

        with self._lock:
            self._jobs[job.job_id] = job
            self._order.append(job.job_id)

        self._emit(job, force=True)
        self._executor.submit(self._run_job, job.job_id)
        return {"ok": True, "job": job.to_dict()}

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return {"ok": False, "error": "Job not found."}
            if job.status in ("done", "cancelled", "error"):
                return {"ok": True, "job": job.to_dict()}
            job.cancel_event.set()
            if job.status == "queued":
                job.status = "cancelled"
                job.phase = "cancelled"
                job.status_detail = "Cancelled"
                job.speed_text = "--"
                job.eta_text = "--"
            else:
                job.status_detail = "Cancelling..."
        self._emit(job, force=True)
        return {"ok": True, "job": job.to_dict()}

    def retry_job(self, job_id: str) -> dict[str, Any]:
        settings = self.storage.get_settings()
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return {"ok": False, "error": "Job not found."}
            if job.status in ("queued", "downloading", "processing"):
                return {"ok": False, "error": "Job is already active."}
            job.cancel_event = threading.Event()
            # Refresh cookie preferences from latest settings if previous failure was cookie/auth related
            if job.needs_cookies or job.needs_instagram_login:
                job.cookies_browser = (settings.get("cookies_browser") or "none").lower()
                job.cookies_file = (settings.get("cookies_file") or "").strip()
            job.status = "queued"
            job.phase = "queued"
            job.phase_step = 0
            job.progress = 0.0
            job.speed_text = "--"
            job.eta_text = "--"
            job.error_message = ""
            job.needs_cookies = False
            job.needs_instagram_login = False
            job.status_detail = "Queued (retry)"
        self._emit(job, force=True)
        self._executor.submit(self._run_job, job.job_id)
        return {"ok": True, "job": job.to_dict()}

    def remove_job(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return {"ok": False, "error": "Job not found."}
            if job.status in ("downloading", "processing"):
                job.cancel_event.set()
            self._jobs.pop(job_id, None)
            if job_id in self._order:
                self._order.remove(job_id)
        return {"ok": True}

    def clear_completed(self) -> list[dict[str, Any]]:
        with self._lock:
            keep = [
                jid
                for jid in self._order
                if jid in self._jobs and self._jobs[jid].status in ("queued", "downloading", "processing")
            ]
            removed = set(self._order) - set(keep)
            for jid in removed:
                self._jobs.pop(jid, None)
            self._order = keep
        return self.list_jobs()

    def _run_job(self, job_id: str) -> None:
        is_meta_social = False
        with self._conc_cond:
            while not self._shutting_down:
                job_check = self._jobs.get(job_id)
                if not job_check or job_check.cancel_event.is_set() or job_check.status == "cancelled":
                    return
                is_meta_social = job_check.platform in ("Instagram", "Facebook")
                # Account Safety Shield: allow max 1 concurrent IG/FB job so cookie sessions aren't hammered
                if self._active_count < self._max_concurrent and (not is_meta_social or self._active_meta_social == 0):
                    break
                self._conc_cond.wait(timeout=0.3)
            if self._shutting_down:
                return
            self._active_count += 1
            if is_meta_social:
                self._active_meta_social += 1

        try:
            with self._lock:
                job = self._jobs.get(job_id)
                if not job or job.cancel_event.is_set() or job.status == "cancelled":
                    return
                job.phase = "fetching"
                job.phase_step = 1
                job.progress = max(job.progress, 5.0)
                job.status = "downloading"
                job.status_detail = "Fetching stream metadata..."
            self._emit(job, force=True)

            try:
                self._execute_ytdlp(job)
            except DownloadCancelledError:
                with self._lock:
                    job.status = "cancelled"
                    job.phase = "cancelled"
                    job.status_detail = "Cancelled"
                    job.speed_text = "--"
                    job.eta_text = "--"
                self._emit(job, force=True)
            except Exception as exc:
                from backend.analyzer import _friendly_ytdlp_error

                raw_err = str(exc)
                friendly = _friendly_ytdlp_error(exc, job.cookies_browser, platform=job.platform)
                raw_low = raw_err.lower()
                friendly_low = friendly.lower()
                needs_cookies = (
                    is_cookie_extraction_error(raw_low)
                    or is_instagram_auth_error(raw_low)
                    or any(kw in friendly_low for kw in ("cookie", "login", "sign in", "private", "age", "403"))
                )
                needs_ig = job.platform == "Instagram" and needs_cookies
                with self._lock:
                    if job.cancel_event.is_set():
                        job.status = "cancelled"
                        job.phase = "cancelled"
                        job.status_detail = "Cancelled"
                    else:
                        job.status = "error"
                        job.phase = "error"
                        job.error_message = friendly
                        job.needs_cookies = needs_cookies
                        job.needs_instagram_login = needs_ig
                        job.status_detail = "Failed"
                    job.speed_text = "--"
                    job.eta_text = "--"
                self._emit(job, force=True)
        finally:
            if is_meta_social and not self._shutting_down:
                time.sleep(1.3)
            with self._conc_cond:
                self._active_count = max(0, self._active_count - 1)
                if is_meta_social:
                    self._active_meta_social = max(0, self._active_meta_social - 1)
                self._conc_cond.notify_all()

    def _execute_ytdlp(self, job: DownloadJob) -> None:
        from backend.analyzer import _get_ytdlp
        yt_dlp = _get_ytdlp()
        from yt_dlp.utils import download_range_func  # type: ignore

        ffmpeg_path, _ = find_ffmpeg()
        start_sec, end_sec = validate_trim_range(job.trim_start, job.trim_end)
        has_trim = start_sec is not None or end_sec is not None

        format_selector, preset_meta = build_format_selector(job.format_preset)
        is_subs_only = preset_meta["kind"] == "subs_only"
        is_audio = preset_meta["kind"] == "audio"
        want_subs = job.subtitle_mode in ("srt", "txt", "both") or is_subs_only

        captured_files: list[str] = []
        captured_subs: list[str] = []
        stream_state: dict[str, Any] = {
            "completed_streams": 0,
            "expect_multi_stream": False,
            "last_downloading_stream": -1,
        }

        def progress_hook(d: dict[str, Any]) -> None:
            if job.cancel_event.is_set():
                raise DownloadCancelledError("Download cancelled by user")

            status = d.get("status")
            if status == "downloading":
                info_dict = d.get("info_dict") or {}
                req_fmts = info_dict.get("requested_formats")
                if isinstance(req_fmts, list) and len(req_fmts) >= 2:
                    stream_state["expect_multi_stream"] = True
                elif not is_audio and not is_subs_only:
                    vc = info_dict.get("vcodec")
                    ac = info_dict.get("acodec")
                    if vc and vc != "none" and (not ac or ac == "none"):
                        stream_state["expect_multi_stream"] = True
                if stream_state["completed_streams"] >= 1:
                    stream_state["expect_multi_stream"] = True

                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                downloaded = d.get("downloaded_bytes") or 0
                frac = max(0.0, min(1.0, float(downloaded) / float(total))) if total else 0.0

                if stream_state["expect_multi_stream"]:
                    if stream_state["completed_streams"] == 0:
                        mapped = 10.0 + frac * 55.0
                        detail = f"Downloading video ({frac * 100.0:.1f}%)"
                    else:
                        mapped = 65.0 + frac * 23.0
                        detail = f"Downloading audio ({frac * 100.0:.1f}%)"
                else:
                    mapped = 10.0 + frac * 78.0
                    detail = f"Downloading ({frac * 100.0:.1f}%)"

                stream_switched = stream_state["last_downloading_stream"] != stream_state["completed_streams"]
                stream_state["last_downloading_stream"] = stream_state["completed_streams"]

                with self._lock:
                    prev_phase = job.phase
                    job.phase = "downloading"
                    job.phase_step = 2
                    job.status = "downloading"
                    job.progress = min(88.0, max(job.progress, mapped))
                    job.speed_text = format_speed(d.get("speed"))
                    job.eta_text = format_eta(d.get("eta"))
                    job.size_text = format_bytes(total or downloaded)
                    job.status_detail = detail
                self._emit(job, force=(prev_phase != "downloading" or stream_switched))
            elif status == "finished":
                fn = d.get("filename")
                if fn:
                    captured_files.append(fn)
                stream_state["completed_streams"] += 1

                if stream_state["expect_multi_stream"] and stream_state["completed_streams"] == 1:
                    with self._lock:
                        job.phase = "downloading"
                        job.phase_step = 2
                        job.status = "downloading"
                        job.progress = min(88.0, max(job.progress, 65.0))
                        job.speed_text = "--"
                        job.eta_text = "--"
                        job.status_detail = "Video downloaded, fetching audio stream..."
                    self._emit(job, force=True)
                else:
                    with self._lock:
                        job.phase = "merging"
                        job.phase_step = 3
                        job.status = "processing"
                        job.progress = min(97.0, max(job.progress, 90.0))
                        job.speed_text = "--"
                        job.eta_text = "--"
                        if is_subs_only:
                            job.status_detail = "Finalizing subtitles..."
                        elif is_audio:
                            job.status_detail = "Extracting audio with FFmpeg..."
                        else:
                            job.status_detail = "Merging with FFmpeg..."
                    self._emit(job, force=True)

        def postprocessor_hook(d: dict[str, Any]) -> None:
            if job.cancel_event.is_set():
                raise DownloadCancelledError("Download cancelled by user")

            pp_status = d.get("status")
            pp_name = str(d.get("postprocessor") or "")
            if "ExtractAudio" in pp_name or is_audio:
                detail = "Extracting audio with FFmpeg..."
            elif "Subtitles" in pp_name or is_subs_only:
                detail = "Converting subtitles with FFmpeg..."
            else:
                detail = "Merging with FFmpeg..."

            if pp_status in ("started", "processing"):
                target = 92.0 if pp_status == "started" else 95.0
                with self._lock:
                    job.phase = "merging"
                    job.phase_step = 3
                    job.status = "processing"
                    job.speed_text = "--"
                    job.eta_text = "--"
                    job.progress = min(97.0, max(job.progress, target))
                    job.status_detail = detail
                self._emit(job, force=True)
            elif pp_status == "finished":
                info_pp = d.get("info_dict") or {}
                fp = info_pp.get("filepath") or d.get("filepath")
                if fp:
                    captured_files.append(fp)
                with self._lock:
                    job.phase = "merging"
                    job.phase_step = 3
                    job.status = "processing"
                    job.progress = min(97.0, max(job.progress, 96.0))
                    job.status_detail = detail
                self._emit(job, force=True)

        out_dir = Path(job.output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        outtmpl = str(out_dir / "%(title).110B [%(id)s].%(ext)s")

        fb_cookies_file = str(self.storage.get_settings().get("fb_cookies_file", "") or "")
        cookie_opts, cookie_source = resolve_cookie_options(
            job.url,
            cookies_browser=job.cookies_browser,
            cookies_file=job.cookies_file,
            fb_cookies_file=fb_cookies_file,
        )

        def build_opts(
            use_download_ranges: bool,
            override_cookie_opts: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            opts: dict[str, Any] = {
                "format": format_selector,
                "outtmpl": outtmpl,
                "quiet": True,
                "no_warnings": True,
                "noplaylist": True,
                "windowsfilenames": True,
                "progress_hooks": [progress_hook],
                "postprocessor_hooks": [postprocessor_hook],
                "postprocessors": [],
                "socket_timeout": 25,
            }
            if ffmpeg_path:
                opts["ffmpeg_location"] = ffmpeg_path
            effective_cookies = cookie_opts if override_cookie_opts is None else override_cookie_opts
            opts.update(effective_cookies)

            if is_subs_only:
                opts["skip_download"] = True

            if not is_subs_only and not is_audio:
                opts["merge_output_format"] = "mp4"

            if is_audio:
                opts["postprocessors"].append(
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": preset_meta["codec"],
                        "preferredquality": preset_meta["quality"],
                    }
                )

            if want_subs:
                langs = [job.subtitle_lang] if job.subtitle_lang else ["en"]
                if "en" not in langs and job.subtitle_lang.startswith("en"):
                    langs.append("en")
                opts["writesubtitles"] = True
                opts["writeautomaticsub"] = True
                opts["subtitleslangs"] = langs
                opts["subtitlesformat"] = "srt/vtt/best"
                opts["postprocessors"].append(
                    {
                        "key": "FFmpegSubtitlesConvertor",
                        "format": "srt",
                    }
                )

            if use_download_ranges and has_trim and not is_subs_only:
                rng_start = start_sec if start_sec is not None else 0.0
                rng_end = end_sec if end_sec is not None else float("inf")
                opts["download_ranges"] = download_range_func(None, [(rng_start, rng_end)])
                opts["force_keyframes_at_cuts"] = True

            return opts

        info: dict[str, Any] | None = None
        used_ranges = bool(has_trim and not is_subs_only)
        try:
            with yt_dlp.YoutubeDL(build_opts(use_download_ranges=used_ranges)) as ydl:
                info = ydl.extract_info(job.url, download=True)
        except DownloadCancelledError:
            raise
        except Exception as exc:
            raw_err = str(exc)
            ig_status = get_ig_session_status()
            if (
                job.platform == "Instagram"
                and ig_status["connected"]
                and cookie_source != "ig_session"
                and (is_cookie_extraction_error(raw_err) or is_instagram_auth_error(raw_err))
            ):
                stream_state["completed_streams"] = 0
                stream_state["expect_multi_stream"] = False
                stream_state["last_downloading_stream"] = -1
                with self._lock:
                    job.phase = "fetching"
                    job.phase_step = 1
                    job.status = "downloading"
                    job.status_detail = "Retrying with Instagram session..."
                    job.progress = max(job.progress, 5.0)
                self._emit(job, force=True)
                with yt_dlp.YoutubeDL(
                    build_opts(
                        use_download_ranges=used_ranges,
                        override_cookie_opts={"cookiefile": ig_status["cookies_file"]},
                    )
                ) as ydl:
                    info = ydl.extract_info(job.url, download=True)
            elif is_cookie_extraction_error(raw_err) and cookie_opts.get("cookiesfrombrowser"):
                stream_state["completed_streams"] = 0
                stream_state["expect_multi_stream"] = False
                stream_state["last_downloading_stream"] = -1
                with self._lock:
                    job.phase = "fetching"
                    job.phase_step = 1
                    job.status = "downloading"
                    job.status_detail = "Browser cookies locked, retrying direct download..."
                    job.progress = max(job.progress, 5.0)
                self._emit(job, force=True)
                with yt_dlp.YoutubeDL(build_opts(use_download_ranges=used_ranges, override_cookie_opts={})) as ydl:
                    info = ydl.extract_info(job.url, download=True)
            elif used_ranges:
                # Fallback: retry full download then trim locally with FFmpeg
                stream_state["completed_streams"] = 0
                stream_state["expect_multi_stream"] = False
                stream_state["last_downloading_stream"] = -1
                with self._lock:
                    job.phase = "fetching"
                    job.phase_step = 1
                    job.status = "downloading"
                    job.status_detail = "Range download unsupported, retrying full + FFmpeg trim..."
                    job.progress = max(job.progress, 5.0)
                self._emit(job, force=True)
                used_ranges = False
                with yt_dlp.YoutubeDL(build_opts(use_download_ranges=False)) as ydl:
                    info = ydl.extract_info(job.url, download=True)
            else:
                raise

        if not info:
            raise RuntimeError("yt-dlp returned no output info.")

        real_title = resolve_smart_media_title(info, fallback=job.title)
        real_duration = info.get("duration")
        info_w = info.get("width")
        info_h = info.get("height")
        resolved_ar = job.aspect_ratio
        if not resolved_ar and info_w and info_h and float(info_h) > 0:
            resolved_ar = round(float(info_w) / float(info_h), 4)

        # Resolve final media file path
        final_media_path = ""
        if not is_subs_only:
            candidates = list(reversed(captured_files))
            req_downloads = info.get("requested_downloads") or []
            for rd in req_downloads:
                if rd.get("filepath"):
                    candidates.insert(0, rd["filepath"])
            for cand in candidates:
                if cand and os.path.isfile(cand):
                    final_media_path = cand
                    break

            if not final_media_path:
                # Try matching expected stem in output_dir
                vid_id = info.get("id") or ""
                if vid_id:
                    for p in out_dir.iterdir():
                        if p.is_file() and f"[{vid_id}]" in p.name and p.suffix.lower() not in (".srt", ".vtt", ".txt", ".part"):
                            final_media_path = str(p)
                            break

            # Verify trim actually took effect; if not (e.g., site ignored download_ranges), run FFmpeg post-trim
            if has_trim and final_media_path and ffmpeg_path:
                actual_dur = _probe_duration_seconds(final_media_path, ffmpeg_path)
                needs_ffmpeg_trim = not used_ranges
                if used_ranges and actual_dur is not None:
                    if end_sec is not None:
                        expected_dur = end_sec - (start_sec or 0.0)
                        if actual_dur > expected_dur + 3.5:
                            needs_ffmpeg_trim = True
                    elif start_sec is not None and real_duration:
                        expected_dur = max(0.5, float(real_duration) - start_sec)
                        if actual_dur > expected_dur + 3.5:
                            needs_ffmpeg_trim = True

                if needs_ffmpeg_trim:
                    with self._lock:
                        job.phase = "merging"
                        job.phase_step = 3
                        job.status = "processing"
                        job.progress = min(97.0, max(job.progress, 94.0))
                        job.status_detail = "Trimming clip with FFmpeg..."
                    self._emit(job, force=True)
                    trimmed = _ffmpeg_trim_file(
                        Path(final_media_path),
                        start_sec=start_sec,
                        end_sec=end_sec,
                        ffmpeg_path=ffmpeg_path,
                        is_audio=is_audio,
                    )
                    final_media_path = str(trimmed)

        # Resolve subtitles & optional clean .txt conversion
        final_sub_path = ""
        if want_subs:
            with self._lock:
                job.phase = "merging"
                job.phase_step = 3
                job.status = "processing"
                job.progress = min(97.0, max(job.progress, 95.0))
                job.status_detail = "Finalizing subtitles..."
            self._emit(job, force=True)
            vid_id = info.get("id") or ""
            sub_candidates: list[Path] = []
            for p in sorted(out_dir.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
                if not p.is_file():
                    continue
                if p.suffix.lower() in (".srt", ".vtt"):
                    if (vid_id and f"[{vid_id}]" in p.name) or (
                        final_media_path and Path(final_media_path).stem in p.stem
                    ):
                        sub_candidates.append(p)

            if not sub_candidates:
                # Fallback check requested_subtitles in info
                req_subs = info.get("requested_subtitles") or {}
                for sub_meta in req_subs.values():
                    fp = sub_meta.get("filepath")
                    if fp and os.path.isfile(fp):
                        sub_candidates.append(Path(fp))

            if sub_candidates:
                primary_sub = sub_candidates[0]
                if job.subtitle_mode in ("txt", "both"):
                    txt_path = clean_subtitle_to_txt(primary_sub)
                    if job.subtitle_mode == "txt":
                        for sc in sub_candidates:
                            sc.unlink(missing_ok=True)
                        final_sub_path = txt_path
                    else:
                        final_sub_path = txt_path
                else:
                    final_sub_path = str(primary_sub)
                captured_subs.append(final_sub_path)
            elif is_subs_only:
                # Offline Whisper AI fallback for platforms without native subtitles (Instagram, Facebook, TikTok, etc.)
                from backend.fb_transcript import extract_reel_transcript

                st_now = self.storage.get_settings()
                w_model = str(st_now.get("whisper_model") or "base")
                w_cpu = str(st_now.get("whisper_cpu_mode") or "balanced")

                def _on_whisper_status(msg: str) -> None:
                    if job.cancel_event.is_set():
                        raise DownloadCancelledError("Download cancelled by user")
                    with self._lock:
                        job.phase = "merging"
                        job.phase_step = 3
                        job.status = "processing"
                        job.progress = min(97.0, max(job.progress, 92.0))
                        job.status_detail = msg
                    self._emit(job, force=True)

                _on_whisper_status(f"No native captions — transcribing with Whisper ({w_model})...")
                w_lang = job.subtitle_lang if job.subtitle_lang and job.subtitle_lang != "auto" else "en"
                tr_res = extract_reel_transcript(
                    job.url,
                    cookies_browser=job.cookies_browser,
                    cookies_file=job.cookies_file,
                    fb_cookies_file=fb_cookies_file,
                    use_whisper=True,
                    model_name=w_model,
                    language=w_lang,
                    cpu_mode=w_cpu,
                    keep_audio=bool(st_now.get("keep_whisper_audio", False)),
                    audio_cache_dir=out_dir,
                    on_status=_on_whisper_status,
                )
                if not tr_res.get("ok") or not str(tr_res.get("text") or "").strip():
                    raise RuntimeError(
                        tr_res.get("error")
                        or f"No subtitles found and Whisper transcription failed for '{job.subtitle_lang}'."
                    )

                stem_base = safe_filename(real_title or "transcript", max_len=90)
                id_suffix = f" [{safe_filename(str(vid_id), max_len=24)}]" if vid_id else ""
                txt_dest = out_dir / f"{stem_base}{id_suffix}.txt"
                srt_dest = out_dir / f"{stem_base}{id_suffix}.srt"
                srt_body = str(tr_res.get("srt") or "").strip()
                txt_body = str(tr_res.get("text") or "").strip()

                if job.subtitle_mode in ("srt", "both") and srt_body:
                    srt_dest.write_text(srt_body + "\n", encoding="utf-8")
                if job.subtitle_mode in ("txt", "both") or not srt_body:
                    txt_dest.write_text(txt_body + "\n", encoding="utf-8")
                    final_sub_path = str(txt_dest)
                else:
                    final_sub_path = str(srt_dest)
                captured_subs.append(final_sub_path)

        primary_path = final_media_path or final_sub_path
        if not primary_path or not os.path.isfile(primary_path):
            raise RuntimeError("Download finished, but output file could not be located.")

        file_size = os.path.getsize(primary_path)
        size_label = format_bytes(file_size)

        with self._lock:
            job.title = real_title
            job.duration_text = format_duration(real_duration) if real_duration else job.duration_text
            job.aspect_ratio = resolved_ar
            job.phase = "done"
            job.phase_step = 4
            job.status = "done"
            job.progress = 100.0
            job.speed_text = "--"
            job.eta_text = "0s"
            job.size_text = size_label
            job.output_path = primary_path
            job.subtitle_path = final_sub_path
            job.status_detail = "Completed"

        self.storage.add_history_item(
            {
                "id": job.job_id,
                "url": job.url,
                "title": job.title,
                "platform": job.platform,
                "thumbnail": job.thumbnail,
                "format_preset": job.format_preset,
                "format_label": PRESET_LABELS.get(job.format_preset, job.format_preset),
                "file_path": primary_path,
                "subtitle_path": final_sub_path,
                "size_text": size_label,
                "duration_text": job.duration_text,
                "aspect_ratio": resolved_ar,
                "completed_at": datetime.now().isoformat(timespec="seconds"),
                "sent_to_studio": None,
            }
        )
        self._emit(job, force=True)

    def shutdown(self) -> None:
        self._shutting_down = True
        with self._lock:
            for job in self._jobs.values():
                job.cancel_event.set()
        with self._conc_cond:
            self._conc_cond.notify_all()
        self._executor.shutdown(wait=False, cancel_futures=True)
