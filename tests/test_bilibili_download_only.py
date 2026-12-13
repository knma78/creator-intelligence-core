import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from config import SETTINGS
from downloader.bilibili_download_only import download_bilibili_only
from infrastructure.cancellation import JobCancelledError


class DownloadOnlyTests(unittest.TestCase):
    def test_download_uses_quality_and_never_runs_analysis(self):
        with tempfile.TemporaryDirectory() as directory:
            def fake_download(_downloader, _yt, options, url):
                self.assertEqual(options["format"], "bv*[height<=720]+ba/b[height<=720]")
                self.assertFalse(options["overwrites"])
                self.assertEqual(options["paths"]["home"], directory)
                path = Path(directory) / options["outtmpl"].replace("%(ext)s", "mp4")
                path.write_bytes(b"video")
                for done in options["post_hooks"]:
                    done(str(path))
            with patch("downloader.bilibili.BilibiliDownloader.probe", return_value={"id": "BV1234567890"}), patch("downloader.bilibili.BilibiliDownloader._run_ytdlp_download", fake_download):
                result = download_bilibili_only("BV1234567890", directory, "720", 1, SETTINGS, lambda *args: None, lambda: False)
            self.assertEqual(len(result["downloaded"]), 1)
            self.assertTrue(Path(result["downloaded"][0]).is_file())
            self.assertEqual(Path(result["downloaded"][0]).parent, Path(directory))
            self.assertEqual(result["failures"], [])

    def test_existing_video_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "BV1234567890-best.mp4"
            target.write_bytes(b"original")
            with patch("downloader.bilibili.BilibiliDownloader.probe", return_value={"id": "BV1234567890"}), patch("downloader.bilibili.BilibiliDownloader._run_ytdlp_download") as download:
                result = download_bilibili_only("BV1234567890", directory, "best", 1, SETTINGS, lambda *args: None, lambda: False)
            download.assert_not_called()
            self.assertEqual(len(result["skipped"]), 1)
            self.assertEqual(target.read_bytes(), b"original")

    def test_invalid_directory_and_quality_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                download_bilibili_only("BV1234567890", directory, "4k", 1, SETTINGS, lambda *args: None, lambda: False)
            with self.assertRaises(ValueError):
                download_bilibili_only("BV1234567890", "relative/path", "best", 1, SETTINGS, lambda *args: None, lambda: False)

    def test_creator_list_does_not_touch_learning_pipeline(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch("downloader.bilibili_download_only.BilibiliUPCrawler.fetch_video_sources", return_value=[{"source_url": "https://www.bilibili.com/video/BV1234567890"}]) as listing, patch("downloader.bilibili.BilibiliDownloader.probe", return_value={"id": "BV1234567890"}), patch("downloader.bilibili.BilibiliDownloader._run_ytdlp_download") as download:
                (Path(directory) / "BV1234567890-best.mp4").write_bytes(b"video")
                result = download_bilibili_only("https://space.bilibili.com/12345", directory, "best", 1, SETTINGS, lambda *args: None, lambda: False)
            listing.assert_called_once_with("https://space.bilibili.com/12345/video", 1, use_cache=False)
            download.assert_not_called()
            self.assertEqual(len(result["skipped"]), 1)

    def test_does_not_mistake_partial_or_unrelated_media_for_final_file(self):
        with tempfile.TemporaryDirectory() as directory:
            for name in ("BV1234567890-best.f80.mp4", "different.mp4", "BV1234567890-best.mp4.part"):
                (Path(directory) / name).write_bytes(b"unrelated")
            with patch("downloader.bilibili.BilibiliDownloader.probe", return_value={"id": "BV1234567890"}), \
                 patch("downloader.bilibili.BilibiliDownloader._run_ytdlp_download") as transfer:
                with self.assertRaisesRegex(RuntimeError, "未返回"):
                    download_bilibili_only("BV1234567890", directory, "best", 1, SETTINGS, lambda *a: None, lambda: False)
                transfer.assert_called_once()

    def test_wrong_final_directory_is_not_success(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as other:
            file = Path(other) / "BV1234567890-best.mp4"
            file.write_bytes(b"media")
            def misplaced(_yt, options, _url):
                options["post_hooks"][0](str(file))
            with patch("downloader.bilibili.BilibiliDownloader.probe", return_value={"id": "BV1234567890"}), \
                 patch("downloader.bilibili.BilibiliDownloader._run_ytdlp_download", side_effect=misplaced):
                with self.assertRaisesRegex(ValueError, "指定目录"):
                    download_bilibili_only("BV1234567890", directory, "best", 1, SETTINGS, lambda *a: None, lambda: False)

    def test_cancelled_job_never_starts_metadata_or_media_request(self):
        with tempfile.TemporaryDirectory() as directory, patch("downloader.bilibili.BilibiliDownloader.probe") as probe:
            with self.assertRaises(JobCancelledError):
                download_bilibili_only("BV1234567890", directory, "720", 1, SETTINGS, lambda *a: None, lambda: True)
            probe.assert_not_called()
