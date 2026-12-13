from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from config import Settings
from downloader.bilibili_common import apply_yt_dlp_auth_options
from downloader.platform_auth import (
    ensure_platform_authorized,
    get_platform_auth_status,
    import_platform_cookies,
    manual_cookie_path,
    resolve_authorized_cookie_file,
    start_platform_login,
    write_platform_auth_status,
)
from downloader.platform_login import serialize_netscape_cookies
from downloader.yt_dlp_common import apply_yt_dlp_options
from webapp.server import _required_auth_platform


def _cookie_line(domain: str, name: str, value: str = "test-value") -> str:
    return f"{domain}\tTRUE\t/\tTRUE\t2147483647\t{name}\t{value}\n"


class PlatformAuthTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        self.settings = Settings(
            base_dir=root,
            output_dir=root / "output",
            cache_dir=root / "cache",
            logs_dir=root / "logs",
            acquisition_use_login=True,
        )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_bilibili_cookie_import_is_persistent_and_used_by_downloader(self) -> None:
        content = "# Netscape HTTP Cookie File\n" + _cookie_line(
            ".bilibili.com",
            "SESSDATA",
        )
        status = import_platform_cookies("bilibili", content, self.settings)

        expected = manual_cookie_path("bilibili", self.settings)
        self.assertTrue(status["ready"])
        self.assertEqual(status["source"], "manual")
        self.assertEqual(resolve_authorized_cookie_file("bilibili", self.settings), expected)

        options: dict[str, object] = {}
        apply_yt_dlp_auth_options(options, self.settings)
        self.assertEqual(options["cookiefile"], str(expected))
        self.assertTrue(options["continuedl"])
        self.assertGreaterEqual(options["fragment_retries"], 1)

    def test_youtube_cookie_import_is_used_by_video_and_channel_downloaders(self) -> None:
        content = "# Netscape HTTP Cookie File\n" + _cookie_line(
            ".youtube.com",
            "LOGIN_INFO",
        )
        status = import_platform_cookies("youtube", content, self.settings)

        expected = manual_cookie_path("youtube", self.settings)
        self.assertTrue(status["ready"])
        options = apply_yt_dlp_options({}, self.settings, "youtube")
        self.assertEqual(options["cookiefile"], str(expected))

    def test_wrong_platform_cookie_is_rejected(self) -> None:
        content = "# Netscape HTTP Cookie File\n" + _cookie_line(
            ".youtube.com",
            "LOGIN_INFO",
        )
        with self.assertRaisesRegex(ValueError, "B站"):
            import_platform_cookies("bilibili", content, self.settings)
        self.assertFalse(
            get_platform_auth_status("bilibili", self.settings)["ready"]
        )

    def test_explicit_authorization_utility_still_checks_saved_session(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "Cookie 授权"):
            ensure_platform_authorized("youtube", self.settings)

    def test_browser_login_cookie_serialization_is_yt_dlp_compatible(self) -> None:
        content = serialize_netscape_cookies(
            [
                {
                    "domain": ".bilibili.com",
                    "path": "/",
                    "name": "SESSDATA",
                    "value": "browser-session",
                    "secure": True,
                    "httpOnly": True,
                    "expires": 2147483647,
                }
            ]
        )
        self.assertIn("#HttpOnly_.bilibili.com", content)
        status = import_platform_cookies("bilibili", content, self.settings)
        self.assertTrue(status["ready"])

    @patch("downloader.platform_auth.subprocess.Popen")
    def test_start_platform_login_launches_background_worker(self, popen) -> None:
        status = start_platform_login("youtube", self.settings)

        self.assertEqual(status["state"], "running")
        self.assertFalse(status["ready"])
        command = popen.call_args.args[0]
        self.assertIn("downloader.platform_login", command)
        self.assertIn("youtube", command)

    def test_platform_login_failure_is_exposed_by_status(self) -> None:
        write_platform_auth_status(
            "bilibili",
            "failed",
            "登录窗口已关闭。",
            self.settings,
            source="web_login",
        )
        status = get_platform_auth_status("bilibili", self.settings)
        self.assertEqual(status["state"], "failed")
        self.assertEqual(status["message"], "登录窗口已关闭。")

    def test_source_routing_requires_only_bilibili_and_youtube_auth(self) -> None:
        self.assertEqual(
            _required_auth_platform("https://www.bilibili.com/video/BV123"),
            "bilibili",
        )
        self.assertEqual(
            _required_auth_platform("https://www.youtube.com/@veritasium"),
            "youtube",
        )
        self.assertEqual(_required_auth_platform("某个UP名称"), "bilibili")
        self.assertIsNone(
            _required_auth_platform("https://www.douyin.com/user/example")
        )
        self.assertIsNone(_required_auth_platform(r"D:\videos\local.mp4"))


if __name__ == "__main__":
    unittest.main()
