"""Comprehensive unit tests for AIPY Media Grabber backend."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from backend.analyzer import extract_quality_options, extract_subtitle_languages
from backend.downloader import QueueManager, build_format_selector
from backend.env_check import check_environment
from backend.storage import StorageManager
from backend.studio_bridge import infer_asset_subdir, list_studio_projects, send_file_to_project
from backend.utils import (
    clean_subtitle_to_txt,
    detect_platform,
    format_bytes,
    format_duration,
    is_valid_url,
    parse_timestamp,
    validate_trim_range,
)


class TestUtils(unittest.TestCase):
    def test_parse_timestamp_formats(self) -> None:
        self.assertIsNone(parse_timestamp(""))
        self.assertIsNone(parse_timestamp(None))
        self.assertEqual(parse_timestamp("45"), 45.0)
        self.assertEqual(parse_timestamp("01:30"), 90.0)
        self.assertEqual(parse_timestamp("01:02:03"), 3723.0)
        with self.assertRaises(ValueError):
            parse_timestamp("-5")
        with self.assertRaises(ValueError):
            parse_timestamp("01:75")

    def test_validate_trim_range_flexible(self) -> None:
        self.assertEqual(validate_trim_range("", ""), (None, None))
        # From-only
        self.assertEqual(validate_trim_range("00:15", ""), (15.0, None))
        # To-only
        self.assertEqual(validate_trim_range("", "00:45"), (0.0, 45.0))
        # Both
        self.assertEqual(validate_trim_range("00:15", "00:45"), (15.0, 45.0))
        with self.assertRaises(ValueError):
            validate_trim_range("00:45", "00:15")
        with self.assertRaises(ValueError):
            validate_trim_range("", "00:00")

    def test_platform_and_url_detection(self) -> None:
        self.assertTrue(is_valid_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ"))
        self.assertFalse(is_valid_url("not-a-url"))
        self.assertEqual(detect_platform("https://youtu.be/abc"), "YouTube")
        self.assertEqual(detect_platform("https://www.instagram.com/reel/xyz/"), "Instagram")
        self.assertEqual(detect_platform("https://www.tiktok.com/@a/video/1"), "TikTok")
        self.assertEqual(detect_platform("https://fb.watch/12345/"), "Facebook")

    def test_clean_subtitle_to_txt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vtt = Path(tmp) / "sample.vtt"
            vtt.write_text(
                "WEBVTT\nKind: captions\nLanguage: en\n\n"
                "1\n00:00:01.000 --> 00:00:03.000\n<c>Hello world</c>\n\n"
                "2\n00:00:03.000 --> 00:00:05.000\nHello world\n\n"
                "3\n00:00:05.000 --> 00:00:08.000\nHello world this is AIPY\n",
                encoding="utf-8",
            )
            out_txt = Path(clean_subtitle_to_txt(vtt))
            self.assertTrue(out_txt.is_file())
            content = out_txt.read_text(encoding="utf-8").strip()
            self.assertEqual(content, "Hello world this is AIPY")

    def test_formatters(self) -> None:
        self.assertEqual(format_duration(65), "01:05")
        self.assertEqual(format_duration(3661), "01:01:01")
        self.assertEqual(format_bytes(1024 * 1024), "1.0 MB")


class TestAnalyzerAndFormats(unittest.TestCase):
    def test_h264_format_priority(self) -> None:
        fmt, meta = build_format_selector("video_1080")
        self.assertIn("vcodec^=avc1", fmt)
        self.assertIn("ba[ext=m4a]", fmt)
        self.assertEqual(meta["kind"], "video")

        afmt, ameta = build_format_selector("audio_mp3")
        self.assertEqual(ameta["codec"], "mp3")
        self.assertEqual(afmt, "ba/b")

    def test_extract_quality_and_subs(self) -> None:
        sample_info = {
            "duration": 100,
            "formats": [
                {"vcodec": "none", "acodec": "mp4a.40.2", "filesize": 1_500_000},
                {"vcodec": "avc1.640028", "acodec": "none", "height": 1080, "filesize": 20_000_000},
                {"vcodec": "avc1.4d401f", "acodec": "none", "height": 720, "filesize": 10_000_000},
            ],
            "subtitles": {"en": [{"name": "English"}]},
            "automatic_captions": {"si": [{"name": "Sinhala"}]},
        }
        quals = extract_quality_options(sample_info)
        ids = [q["id"] for q in quals]
        self.assertIn("video_best", ids)
        self.assertIn("video_1080", ids)
        self.assertIn("video_720", ids)
        self.assertIn("audio_mp3", ids)
        self.assertNotIn("video_2160", ids)

        subs = extract_subtitle_languages(sample_info)
        self.assertEqual([s["code"] for s in subs], ["en", "si"])


class TestStorageAndStudioBridge(unittest.TestCase):
    def test_storage_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "data" / "state.json"
            store = StorageManager(data_file=state_path)
            store.update_settings({"cookies_browser": "edge", "max_concurrent": 3})
            store.add_history_item({"id": "abc", "title": "Demo", "file_path": "demo.mp4"})

            reloaded = StorageManager(data_file=state_path)
            self.assertEqual(reloaded.get_settings()["cookies_browser"], "edge")
            self.assertEqual(reloaded.get_settings()["max_concurrent"], 3)
            self.assertEqual(len(reloaded.get_history()), 1)
            reloaded.mark_sent_to_studio("abc", "C:/dest/demo.mp4", "Test-MCP")
            self.assertEqual(reloaded.get_history()[0]["sent_to_studio"]["project_name"], "Test-MCP")

    def test_studio_bridge_copy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "AIPY-Video-Studio"
            proj = root / "projects" / "demo_proj"
            (proj / "assets" / "backgrounds").mkdir(parents=True)
            (proj / "assets" / "audio").mkdir(parents=True)
            (root / "projects_registry.json").write_text(
                json.dumps([{"path": str(proj), "name": "Demo Project", "width": 1080, "height": 1920, "fps": 60}]),
                encoding="utf-8",
            )

            listed = list_studio_projects(root)
            self.assertTrue(listed["ok"])
            self.assertEqual(len(listed["projects"]), 1)

            src_vid = Path(tmp) / "clip.mp4"
            src_vid.write_bytes(b"mp4bytes")
            res1 = send_file_to_project(src_vid, proj, "auto")
            self.assertTrue(res1["ok"])
            self.assertEqual(res1["subdir"], "assets/backgrounds")
            self.assertTrue(Path(res1["dest_path"]).is_file())

            # Collision handling creates _1
            res2 = send_file_to_project(src_vid, proj, "auto")
            self.assertTrue(res2["ok"])
            self.assertTrue(res2["dest_path"].endswith("clip_1.mp4"))

            self.assertEqual(infer_asset_subdir("song.mp3"), "assets/audio")
            self.assertEqual(infer_asset_subdir("notes.txt"), "assets/subtitles")


class TestEnvironmentAndQueue(unittest.TestCase):
    def test_check_environment(self) -> None:
        env = check_environment()
        self.assertTrue(env["pywebview"]["installed"])
        self.assertTrue(env["yt_dlp"]["installed"])
        self.assertTrue(env["ffmpeg"]["installed"])

    def test_queue_validation_and_cancel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = StorageManager(data_file=Path(tmp) / "state.json")
            qm = QueueManager(store)
            try:
                bad = qm.enqueue({"url": "not-valid"})
                self.assertFalse(bad["ok"])

                bad_trim = qm.enqueue({"url": "https://youtu.be/abc", "trim_start": "00:30", "trim_end": "00:10"})
                self.assertFalse(bad_trim["ok"])

                # Verify single-sided trim validation accepts From-only and To-only
                self.assertEqual(validate_trim_range("00:10", ""), (10.0, None))
                self.assertEqual(validate_trim_range("", "00:25"), (0.0, 25.0))
            finally:
                qm.shutdown()


if __name__ == "__main__":
    unittest.main()
