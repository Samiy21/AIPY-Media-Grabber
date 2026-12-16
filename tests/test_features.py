"""Unit tests for M1 features: progress phases, clipboard/range utils, analyzer telemetry, and storage."""

from __future__ import annotations

import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import app as app_module
from backend.analyzer import (
    analyze_url,
    clear_analyze_cache,
    extract_quality_options,
    is_explicit_playlist_url,
)
from backend.downloader import DownloadJob, QueueManager
from backend.storage import DEFAULT_SETTINGS, StorageManager
from backend.utils import (
    extract_urls_from_text,
    parse_index_range,
    read_windows_clipboard_text,
)


class TestProgressPhasesAndHooks(unittest.TestCase):
    def _run_with_fake_ytdlp(
        self,
        preset: str,
        hook_sequence_fn,
        create_ext: str = ".mp4",
    ) -> tuple[list[dict], dict]:
        events: list[dict] = []
        with tempfile.TemporaryDirectory() as tmp:
            store = StorageManager(data_file=Path(tmp) / "state.json")
            out_dir = Path(tmp) / "out"
            out_dir.mkdir(parents=True, exist_ok=True)
            qm = QueueManager(store, on_update=lambda d: events.append(dict(d)))
            try:
                job = DownloadJob(
                    job_id="job001",
                    url="https://www.youtube.com/watch?v=test123",
                    title="Test Video",
                    platform="YouTube",
                    thumbnail="",
                    format_preset=preset,
                    cookies_browser="none",
                    trim_start="",
                    trim_end="",
                    subtitle_mode="none",
                    subtitle_lang="en",
                    output_dir=str(out_dir),
                )
                with qm._lock:
                    qm._jobs[job.job_id] = job
                    qm._order.append(job.job_id)

                class FakeYoutubeDL:
                    def __init__(self, opts):
                        self.opts = opts

                    def __enter__(self):
                        return self

                    def __exit__(self, exc_type, exc, tb):
                        return False

                    def extract_info(self, url, download=True):
                        final_file = out_dir / f"Test Video [test123]{create_ext}"
                        hook_sequence_fn(self.opts, out_dir, final_file)
                        return {
                            "id": "test123",
                            "title": "Test Video",
                            "duration": 60,
                            "requested_downloads": [{"filepath": str(final_file)}],
                        }

                fake_ytdlp = types.ModuleType("yt_dlp")
                fake_ytdlp.YoutubeDL = FakeYoutubeDL
                fake_ytdlp_utils = types.ModuleType("yt_dlp.utils")
                fake_ytdlp_utils.download_range_func = lambda *a, **kw: None

                with mock.patch.dict(
                    sys.modules,
                    {"yt_dlp": fake_ytdlp, "yt_dlp.utils": fake_ytdlp_utils},
                ):
                    qm._run_job(job.job_id)

                return events, job.to_dict()
            finally:
                qm.shutdown()

    def test_single_stream_monotonic_phases_without_dropping_transitions(self) -> None:
        def run_hooks(opts, out_dir: Path, final_file: Path):
            ph = opts["progress_hooks"][0]
            pp = opts["postprocessor_hooks"][0]
            part_file = out_dir / "Test Video [test123].mp4"
            ph({"status": "downloading", "downloaded_bytes": 500, "total_bytes": 1000, "speed": 102400, "eta": 2})
            ph({"status": "downloading", "downloaded_bytes": 1000, "total_bytes": 1000, "speed": 102400, "eta": 0})
            part_file.write_bytes(b"mp4data")
            ph({"status": "finished", "filename": str(part_file)})
            pp({"status": "started", "postprocessor": "FFmpegVideoRemuxer"})
            pp({"status": "processing", "postprocessor": "FFmpegVideoRemuxer"})
            pp({"status": "finished", "postprocessor": "FFmpegVideoRemuxer", "info_dict": {"filepath": str(final_file)}})

        events, final_job = self._run_with_fake_ytdlp("video_1080", run_hooks)
        phases = [e["phase"] for e in events]
        steps = [e["phase_step"] for e in events]
        progresses = [e["progress"] for e in events]

        # Every phase transition must be emitted even within milliseconds
        self.assertIn("fetching", phases)
        self.assertIn("downloading", phases)
        self.assertIn("merging", phases)
        self.assertIn("done", phases)
        self.assertEqual(final_job["phase"], "done")
        self.assertEqual(final_job["phase_step"], 4)
        self.assertEqual(final_job["progress"], 100.0)
        self.assertEqual(final_job["eta_text"], "0s")
        self.assertEqual(final_job["status_detail"], "Completed")

        # Monotonic phase_step and progress
        self.assertEqual(steps, sorted(steps))
        self.assertEqual(progresses, sorted(progresses))
        self.assertGreaterEqual(events[phases.index("fetching")]["progress"], 5.0)
        self.assertLessEqual(events[phases.index("merging")]["progress"], 97.0)
        self.assertGreaterEqual(events[phases.index("merging")]["progress"], 90.0)

    def test_multistream_bv_plus_ba_never_resets_progress(self) -> None:
        def run_hooks(opts, out_dir: Path, final_file: Path):
            ph = opts["progress_hooks"][0]
            pp = opts["postprocessor_hooks"][0]
            v_part = out_dir / "Test Video [test123].f137.mp4"
            a_part = out_dir / "Test Video [test123].f140.m4a"

            # Stream 1: video-only stream
            ph({
                "status": "downloading",
                "downloaded_bytes": 500,
                "total_bytes": 1000,
                "info_dict": {"vcodec": "avc1.640028", "acodec": "none"},
            })
            ph({
                "status": "downloading",
                "downloaded_bytes": 1000,
                "total_bytes": 1000,
                "info_dict": {"vcodec": "avc1.640028", "acodec": "none"},
            })
            v_part.write_bytes(b"video")
            ph({"status": "finished", "filename": str(v_part)})

            # Stream 2: audio stream starts at 0 bytes — progress must NOT reset below 65%
            ph({
                "status": "downloading",
                "downloaded_bytes": 0,
                "total_bytes": 500,
                "info_dict": {"vcodec": "none", "acodec": "mp4a.40.2"},
            })
            ph({
                "status": "downloading",
                "downloaded_bytes": 500,
                "total_bytes": 500,
                "info_dict": {"vcodec": "none", "acodec": "mp4a.40.2"},
            })
            a_part.write_bytes(b"audio")
            ph({"status": "finished", "filename": str(a_part)})

            pp({"status": "started", "postprocessor": "FFmpegMerger"})
            pp({"status": "processing", "postprocessor": "FFmpegMerger"})
            final_file.write_bytes(b"merged_mp4")
            pp({"status": "finished", "postprocessor": "FFmpegMerger", "info_dict": {"filepath": str(final_file)}})

        events, final_job = self._run_with_fake_ytdlp("video_best", run_hooks)
        progresses = [e["progress"] for e in events]
        self.assertEqual(progresses, sorted(progresses))

        # Verify audio stream downloading stays >= 65% and <= 88%
        audio_dl_events = [e for e in events if "Downloading audio" in e["status_detail"]]
        self.assertTrue(audio_dl_events)
        for ev in audio_dl_events:
            self.assertGreaterEqual(ev["progress"], 65.0)
            self.assertLessEqual(ev["progress"], 88.0)
            self.assertEqual(ev["phase"], "downloading")

        # Merging phase was triggered with FFmpeg label
        merging_events = [e for e in events if e["phase"] == "merging"]
        self.assertTrue(merging_events)
        self.assertTrue(any("Merging with FFmpeg" in e["status_detail"] for e in merging_events))
        self.assertEqual(final_job["phase"], "done")
        self.assertEqual(final_job["progress"], 100.0)

    def test_error_and_retry_reset_phase(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = StorageManager(data_file=Path(tmp) / "state.json")
            qm = QueueManager(store)
            try:
                job = DownloadJob(
                    job_id="err01",
                    url="https://youtu.be/fail",
                    title="Fail Video",
                    platform="YouTube",
                    thumbnail="",
                    format_preset="video_1080",
                    cookies_browser="none",
                    trim_start="",
                    trim_end="",
                    subtitle_mode="none",
                    subtitle_lang="en",
                    output_dir=tmp,
                )
                with qm._lock:
                    qm._jobs[job.job_id] = job
                    qm._order.append(job.job_id)

                fake_ytdlp = types.ModuleType("yt_dlp")

                class FailingYDL:
                    def __init__(self, opts):
                        pass

                    def __enter__(self):
                        return self

                    def __exit__(self, *a):
                        return False

                    def extract_info(self, url, download=True):
                        raise RuntimeError("Network error")

                fake_ytdlp.YoutubeDL = FailingYDL
                fake_ytdlp_utils = types.ModuleType("yt_dlp.utils")
                fake_ytdlp_utils.download_range_func = lambda *a, **kw: None

                with mock.patch.dict(sys.modules, {"yt_dlp": fake_ytdlp, "yt_dlp.utils": fake_ytdlp_utils}):
                    qm._run_job(job.job_id)

                self.assertEqual(job.phase, "error")
                self.assertEqual(job.phase_step, 1)  # stayed at fetching step
                self.assertEqual(job.status, "error")

                with mock.patch.object(qm._executor, "submit"):
                    res = qm.retry_job(job.job_id)
                self.assertTrue(res["ok"])
                self.assertEqual(res["job"]["phase"], "queued")
                self.assertEqual(res["job"]["phase_step"], 0)
                self.assertEqual(res["job"]["progress"], 0.0)
            finally:
                qm.shutdown()


class TestClipboardAndRangeHelpers(unittest.TestCase):
    def test_extract_urls_from_text_dedupes_and_strips_punctuation(self) -> None:
        raw = (
            "Check this out: https://www.youtube.com/watch?v=dQw4w9WgXcQ, "
            "and (https://youtu.be/abc123). "
            "Duplicate: https://www.youtube.com/watch?v=dQw4w9WgXcQ! "
            "Wiki: https://en.wikipedia.org/wiki/Python_(programming_language); "
            "Invalid: ftp://example.com/file and http://not_valid_host? "
        )
        urls = extract_urls_from_text(raw)
        self.assertEqual(
            urls,
            [
                "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                "https://youtu.be/abc123",
                "https://en.wikipedia.org/wiki/Python_(programming_language)",
                "http://not_valid_host",
            ],
        )
        self.assertEqual(extract_urls_from_text(""), [])
        self.assertEqual(extract_urls_from_text(None), [])

    def test_parse_index_range(self) -> None:
        self.assertEqual(parse_index_range("1-5, 8, 10-12", 15), [1, 2, 3, 4, 5, 8, 10, 11, 12])
        # Reversed range & clamping
        self.assertEqual(parse_index_range("5-3, 0-2, 9-20", 10), [1, 2, 3, 4, 5, 9, 10])
        # Invalid tokens ignored safely
        self.assertEqual(parse_index_range("abc, -5, 2, 99, ; 4-3", 6), [2, 3, 4])
        self.assertEqual(parse_index_range("1-5", 0), [])
        self.assertEqual(parse_index_range("", 10), [])

    def test_read_windows_clipboard_text_safe_fallback(self) -> None:
        # Non-Windows returns ""
        with mock.patch("backend.utils.os.name", "posix"):
            self.assertEqual(read_windows_clipboard_text(), "")
        # Calling directly never raises even if clipboard is locked or empty
        res = read_windows_clipboard_text()
        self.assertIsInstance(res, str)

    def test_grabber_api_read_clipboard_links(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("backend.storage.DEFAULT_DATA_FILE", Path(tmp) / "state.json"):
                api = app_module.GrabberApi()
                try:
                    with mock.patch(
                        "app.read_windows_clipboard_text",
                        return_value="https://youtu.be/one\nhttps://youtu.be/two\nhttps://youtu.be/one",
                    ):
                        res = api.read_clipboard_links()
                    self.assertTrue(res["ok"])
                    self.assertTrue(res["raw_present"])
                    self.assertEqual(res["urls"], ["https://youtu.be/one", "https://youtu.be/two"])
                    self.assertTrue(res["signature"])

                    with mock.patch("app.read_windows_clipboard_text", return_value="just plain text"):
                        res2 = api.read_clipboard_links()
                    self.assertTrue(res2["ok"])
                    self.assertTrue(res2["raw_present"])
                    self.assertEqual(res2["urls"], [])
                    self.assertEqual(res2["signature"], "")

                    with mock.patch("app.read_windows_clipboard_text", return_value=""):
                        res3 = api.read_clipboard_links()
                    self.assertFalse(res3["raw_present"])
                    self.assertEqual(res3["urls"], [])
                finally:
                    api.queue.shutdown()


class TestAnalyzerTelemetryAndStorageSettings(unittest.TestCase):
    def test_extract_quality_options_telemetry_and_audio_sizes(self) -> None:
        sample_info = {
            "duration": 120,
            "formats": [
                {"vcodec": "none", "acodec": "mp4a.40.2", "ext": "m4a", "abr": 128.0, "filesize": 1_920_000},
                {"vcodec": "none", "acodec": "opus", "ext": "webm", "abr": 160.0, "filesize": 2_400_000},
                {
                    "vcodec": "avc1.640028",
                    "acodec": "none",
                    "width": 1920,
                    "height": 1080,
                    "fps": 60,
                    "vbr": 4200.0,
                    "tbr": 4200.0,
                    "filesize": 63_000_000,
                },
                {
                    "vcodec": "vp09.00.41.08",
                    "acodec": "none",
                    "width": 1280,
                    "height": 720,
                    "fps": 30,
                    "tbr": 2100.0,
                },
            ],
        }
        quals = extract_quality_options(sample_info)
        by_id = {q["id"]: q for q in quals}

        required_keys = {
            "id", "label", "kind", "height", "width", "fps",
            "vcodec", "acodec", "vbr_kbps", "abr_kbps", "tbr_kbps",
            "est_bytes", "size_text", "detail_text",
        }
        for q in quals:
            self.assertTrue(required_keys.issubset(q.keys()), f"Missing keys in {q['id']}")

        vbest = by_id["video_best"]
        self.assertEqual(vbest["vcodec"], "H.264")
        self.assertEqual(vbest["acodec"], "AAC")
        self.assertEqual(vbest["width"], 1920)
        self.assertEqual(vbest["height"], 1080)
        self.assertEqual(vbest["fps"], 60)
        self.assertGreater(vbest["est_bytes"], 63_000_000)
        self.assertTrue(vbest["size_text"].startswith("~"))
        self.assertIn("H.264 + AAC", vbest["detail_text"])

        v720 = by_id["video_720"]
        self.assertEqual(v720["vcodec"], "VP9")
        self.assertIsNotNone(v720["est_bytes"])
        self.assertTrue(v720["size_text"].startswith("~"))

        mp3 = by_id["audio_mp3"]
        self.assertEqual(mp3["acodec"], "MP3")
        self.assertEqual(mp3["abr_kbps"], 320.0)
        self.assertEqual(mp3["est_bytes"], int(round((320.0 * 1000.0 / 8.0) * 120)))
        self.assertTrue(mp3["size_text"].startswith("~"))

        m4a = by_id["audio_m4a"]
        self.assertEqual(m4a["acodec"], "AAC")
        self.assertEqual(m4a["est_bytes"], 1_920_000)
        self.assertTrue(m4a["size_text"].startswith("~"))

        wav = by_id["audio_wav"]
        self.assertEqual(wav["acodec"], "PCM")
        self.assertEqual(wav["abr_kbps"], 1411.2)
        self.assertEqual(wav["est_bytes"], int(round((1411.2 * 1000.0 / 8.0) * 120)))
        self.assertTrue(wav["size_text"].startswith("~"))

    def test_analyze_url_playlist_and_single_duration(self) -> None:
        fake_ytdlp = types.ModuleType("yt_dlp")

        class FakePlaylistYDL:
            def __init__(self, opts):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def extract_info(self, url, download=False):
                return {
                    "_type": "playlist",
                    "title": "My Playlist",
                    "uploader": "Channel",
                    "entries": [
                        {"id": "vid1", "title": "First", "url": "vid1", "duration": 95, "thumbnail": ""},
                        {"id": "vid2", "title": "Second", "url": "https://youtu.be/vid2", "duration": None, "thumbnail": ""},
                    ],
                }

        fake_ytdlp.YoutubeDL = FakePlaylistYDL
        with mock.patch.dict(sys.modules, {"yt_dlp": fake_ytdlp}), mock.patch(
            "backend.analyzer.fetch_thumbnail_data_url", return_value=""
        ):
            res = analyze_url("https://www.youtube.com/playlist?list=PL123")
        self.assertTrue(res["ok"])
        self.assertTrue(res["is_playlist"])
        self.assertEqual(len(res["entries"]), 2)
        self.assertEqual(res["entries"][0]["url"], "https://www.youtube.com/watch?v=vid1")
        self.assertEqual(res["entries"][0]["duration"], 95)
        self.assertEqual(res["entries"][0]["duration_text"], "01:35")
        self.assertIsNone(res["entries"][1]["duration"])

    def test_explicit_playlist_detection_and_analyze_cache(self) -> None:
        self.assertTrue(is_explicit_playlist_url("https://www.youtube.com/playlist?list=PL123"))
        self.assertFalse(is_explicit_playlist_url("https://www.youtube.com/watch?v=abc&list=RDabc"))
        self.assertFalse(is_explicit_playlist_url("https://youtu.be/abc?list=PL123"))

        clear_analyze_cache()
        calls = {"n": 0}
        fake_ytdlp = types.ModuleType("yt_dlp")

        class FakeFastYDL:
            def __init__(self, opts):
                self.opts = opts

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def extract_info(self, url, download=False):
                calls["n"] += 1
                self.last_noplaylist = self.opts.get("noplaylist")
                return {
                    "id": "abc",
                    "title": "Fast Video",
                    "uploader": "Creator",
                    "duration": 20,
                    "formats": [{"vcodec": "avc1", "acodec": "mp4a.40.2", "height": 720}],
                    "thumbnail": "",
                }

        fake_ytdlp.YoutubeDL = FakeFastYDL
        with mock.patch.dict(sys.modules, {"yt_dlp": fake_ytdlp}):
            r1 = analyze_url("https://www.youtube.com/watch?v=abc&list=RDabc")
            r2 = analyze_url("https://www.youtube.com/watch?v=abc&list=RDabc")

        self.assertTrue(r1["ok"])
        self.assertTrue(r2["ok"])
        self.assertTrue(r2.get("cached"))
        self.assertEqual(calls["n"], 1)

    def test_storage_default_format_and_clipboard_autodetect(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.json"
            # Legacy state file without new keys
            state_path.write_text(
                json.dumps({
                    "settings": {"cookies_browser": "chrome", "max_concurrent": 2},
                    "history": [{"id": "old1", "title": "Legacy"}],
                }),
                encoding="utf-8",
            )
            store = StorageManager(data_file=state_path)
            s = store.get_settings()
            self.assertEqual(s["default_format"], DEFAULT_SETTINGS["default_format"])
            self.assertTrue(s["clipboard_autodetect"])
            self.assertEqual(len(store.get_history()), 1)

            updated = store.update_settings({
                "default_format": "audio_mp3",
                "clipboard_autodetect": False,
            })
            self.assertEqual(updated["default_format"], "audio_mp3")
            self.assertFalse(updated["clipboard_autodetect"])

            # Invalid default_format ignored cleanly
            after_bad = store.update_settings({"default_format": "bogus_preset"})
            self.assertEqual(after_bad["default_format"], "audio_mp3")

    def test_frameless_window_controls_and_icon(self) -> None:
        self.assertTrue(app_module.APP_ICON.is_file())
        api = app_module.GrabberApi()
        calls: list[str] = []

        class FakeEvents:
            closing = []
            closed = []

            def __init__(self):
                class _Evt:
                    def __iadd__(self, fn):
                        return self
                self.closing = _Evt()
                self.closed = _Evt()

        class FakeWin:
            uid = "fake"
            events = FakeEvents()

            def minimize(self):
                calls.append("minimize")

            def maximize(self):
                calls.append("maximize")

            def restore(self):
                calls.append("restore")

            def destroy(self):
                calls.append("destroy")

        try:
            api.attach_window(FakeWin())
            self.assertTrue(api.minimize_window()["ok"])
            r1 = api.toggle_maximize_window()
            self.assertTrue(r1["ok"] and r1["maximized"] is True)
            r2 = api.toggle_maximize_window()
            self.assertTrue(r2["ok"] and r2["maximized"] is False)
            self.assertTrue(api.close_window()["ok"])
            self.assertEqual(calls, ["minimize", "maximize", "restore", "destroy"])
        finally:
            api.queue.shutdown()


class TestInstagramSessionAndFallbacks(unittest.TestCase):
    def test_netscape_cookie_write_and_ytdlp_load(self) -> None:
        from http.cookies import SimpleCookie
        from yt_dlp.cookies import YoutubeDLCookieJar
        from backend.ig_session import (
            clear_ig_session,
            get_ig_session_status,
            resolve_cookie_options,
            write_netscape_cookies,
        )

        sc1 = SimpleCookie()
        sc1["sessionid"] = "abc123%3Axyz"
        sc1["sessionid"]["domain"] = ".instagram.com"
        sc1["sessionid"]["path"] = "/"
        sc1["sessionid"]["secure"] = True
        sc1["sessionid"]["expires"] = "Wed, 01 Dec 2027 12:00:00 GMT"

        sc2 = SimpleCookie()
        sc2["ds_user_id"] = "987654321"
        sc2["ds_user_id"]["domain"] = ".instagram.com"
        sc2["ds_user_id"]["path"] = "/"

        sc_other = SimpleCookie()
        sc_other["unrelated"] = "skipme"
        sc_other["unrelated"]["domain"] = ".example.com"

        with tempfile.TemporaryDirectory() as tmp:
            cookie_path = Path(tmp) / "instagram_cookies.txt"
            meta = write_netscape_cookies([sc1, sc2, sc_other], target_path=cookie_path)
            self.assertTrue(meta["connected"])
            self.assertTrue(meta["has_sessionid"])
            self.assertEqual(meta["user_id"], "987654321")
            self.assertEqual(meta["cookie_count"], 2)

            jar = YoutubeDLCookieJar(str(cookie_path))
            jar.load(ignore_discard=True, ignore_expires=True)
            names = {c.name: c.value for c in jar}
            self.assertEqual(names.get("sessionid"), "abc123%3Axyz")
            self.assertEqual(names.get("ds_user_id"), "987654321")
            self.assertNotIn("unrelated", names)

            status = get_ig_session_status(cookie_path)
            self.assertTrue(status["connected"])

            # Default cookies_browser='none' automatically selects ig_session for Instagram
            ig_opts, ig_tag = resolve_cookie_options(
                "https://www.instagram.com/share/EPNWvfVi3",
                cookies_browser="none",
                ig_cookies_path=cookie_path,
            )
            self.assertEqual(ig_tag, "ig_session")
            self.assertEqual(ig_opts["cookiefile"], str(cookie_path))

            # Non-Instagram URL stays anonymous under 'none'
            yt_opts, yt_tag = resolve_cookie_options(
                "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                cookies_browser="none",
                ig_cookies_path=cookie_path,
            )
            self.assertEqual(yt_tag, "none")
            self.assertEqual(yt_opts, {})

            cleared = clear_ig_session(cookie_path)
            self.assertFalse(cleared["connected"])

    def test_analyzer_instagram_dpapi_fallback_and_auth_flag(self) -> None:
        from backend.analyzer import analyze_url, clear_analyze_cache

        clear_analyze_cache()
        fake_ytdlp = types.ModuleType("yt_dlp")
        seen_opts: list[dict] = []

        class FakeYDL:
            def __init__(self, opts):
                self.opts = opts
                seen_opts.append(opts)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=False):
                if self.opts.get("cookiesfrombrowser"):
                    raise RuntimeError("ERROR: Failed to decrypt with DPAPI.")
                if self.opts.get("cookiefile") == "FAKE_IG_COOKIES":
                    return {
                        "id": "DgsLIAiBaxK",
                        "title": "Video by creator",
                        "uploader": "creator",
                        "duration": 18,
                        "formats": [{"format_id": "1", "ext": "mp4", "vcodec": "avc1", "acodec": "mp4a", "height": 1080, "width": 608}],
                    }
                raise RuntimeError("ERROR: [Instagram] DgsLIAiBaxK: Instagram sent an empty media response.")

        fake_ytdlp.YoutubeDL = FakeYDL

        with mock.patch.dict(sys.modules, {"yt_dlp": fake_ytdlp}), mock.patch(
            "backend.analyzer.find_ffmpeg", return_value=(None, None)
        ):
            # Without connected IG session, reports needs_instagram_login=True cleanly
            with mock.patch(
                "backend.analyzer.get_ig_session_status",
                return_value={"connected": False, "cookies_file": ""},
            ), mock.patch(
                "backend.ig_session.get_ig_session_status",
                return_value={"connected": False, "cookies_file": ""},
            ):
                res_fail = analyze_url("https://www.instagram.com/share/EPNWvfVi3", cookies_browser="edge")
                self.assertFalse(res_fail["ok"])
                self.assertTrue(res_fail["needs_cookies"])
                self.assertTrue(res_fail["needs_instagram_login"])
                self.assertIn("Connect Instagram", res_fail["error"])

            clear_analyze_cache()
            # With connected IG session, edge DPAPI error falls back cleanly to cookiefile
            with mock.patch(
                "backend.analyzer.get_ig_session_status",
                return_value={"connected": True, "cookies_file": "FAKE_IG_COOKIES"},
            ), mock.patch(
                "backend.ig_session.get_ig_session_status",
                return_value={"connected": True, "cookies_file": "FAKE_IG_COOKIES"},
            ):
                res_ok = analyze_url("https://www.instagram.com/share/EPNWvfVi3", cookies_browser="edge")
                self.assertTrue(res_ok["ok"])
                self.assertEqual(res_ok["id"], "DgsLIAiBaxK")
                self.assertEqual(res_ok["cookie_source"], "ig_session")
                self.assertTrue(any(o.get("cookiefile") == "FAKE_IG_COOKIES" for o in seen_opts))


if __name__ == "__main__":
    unittest.main()
