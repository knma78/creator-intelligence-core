from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from config import Settings
from downloader.bilibili_up import BilibiliUPCrawler
from downloader.youtube import YoutubeDownloader
from downloader.youtube_channel import YoutubeChannelCrawler, _humanize_youtube_channel_error
from downloader.yt_dlp_common import apply_yt_dlp_options
from infrastructure.cancellation import JobCancelledError


class PlatformAnonymousRuntimeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.settings = Settings(base_dir=root, cache_dir=root/'cache', output_dir=root/'output', logs_dir=root/'logs')

    def test_youtube_uses_installed_node_in_anonymous_mode(self):
        with patch('downloader.yt_dlp_common.shutil.which', side_effect=lambda name: 'C:/node.exe' if name == 'node' else None):
            options = apply_yt_dlp_options({}, self.settings, 'youtube')
        self.assertEqual(options['js_runtimes'], {'node': {'path': 'C:/node.exe'}})
        self.assertNotIn('cookiefile', options)
        self.assertEqual(apply_yt_dlp_options({'js_runtimes': {}}, self.settings, 'youtube')['js_runtimes'], {})

    def test_youtube_network_attempts_are_bounded(self):
        options = YoutubeDownloader(self.settings)._base_options(True)
        self.assertEqual(options['socket_timeout'], 15)
        self.assertEqual(options['retries'], 1)
        self.assertEqual(options['extractor_retries'], 1)

    def test_cookie_word_does_not_turn_technical_error_into_login_requirement(self):
        text = 'Failed parsing cookie database schema'
        self.assertEqual(_humanize_youtube_channel_error(RuntimeError(text)), text)
        self.assertIn('人工验证', YoutubeDownloader._humanize_error(RuntimeError('Sign in to confirm you are not a bot')))

    def test_youtube_lazy_pages_are_consumed_before_client_closes_and_bounded(self):
        closed = False
        consumed = []
        def entries():
            for n in range(10):
                self.assertFalse(closed)
                consumed.append(n)
                yield {'id': str(n)}
        def close(*args):
            nonlocal closed
            closed = True
        ydl = MagicMock()
        ydl.__enter__.return_value = ydl
        ydl.__exit__.side_effect = close
        ydl.extract_info.return_value = {'entries': entries()}
        with patch('yt_dlp.YoutubeDL', return_value=ydl):
            info = YoutubeChannelCrawler(self.settings)._extract_channel_info('https://www.youtube.com/@test/videos', 3)
        self.assertTrue(closed)
        self.assertEqual(consumed, [0, 1, 2])
        self.assertIsInstance(info['entries'], list)

    def test_youtube_does_not_retry_explicit_verification(self):
        ydl = MagicMock()
        ydl.__enter__.return_value = ydl
        ydl.extract_info.side_effect = RuntimeError('Sign in to confirm you are not a bot')
        with patch('yt_dlp.YoutubeDL', return_value=ydl) as factory, patch('downloader.youtube_channel.sleep_with_cancellation') as sleep:
            with self.assertRaises(RuntimeError):
                YoutubeChannelCrawler(self.settings)._extract_channel_info('https://www.youtube.com/@test/videos', 3)
        self.assertEqual(factory.call_count, 1)
        sleep.assert_not_called()

    def test_bilibili_restriction_is_not_retried_and_session_closes(self):
        crawler = BilibiliUPCrawler(self.settings)
        session = Mock()
        session.get.return_value.json.return_value = {'code': -352, 'message': 'blocked'}
        with patch('downloader.bilibili_up.create_bilibili_session', return_value=session) as create, \
             patch('downloader.bilibili_up.sign_wbi_params', return_value={}), \
             patch('downloader.bilibili_up.sleep_with_cancellation') as sleep:
            with self.assertRaisesRegex(RuntimeError, '-352'):
                crawler._fetch_api_page('12345', 1, 3)
        self.assertEqual(create.call_count, 1)
        sleep.assert_not_called()
        session.close.assert_called_once()

    def test_bilibili_cancel_is_not_swallowed_by_retry(self):
        crawler = BilibiliUPCrawler(self.settings)
        session = Mock()
        with patch('downloader.bilibili_up.create_bilibili_session', return_value=session), \
             patch('downloader.bilibili_up.sign_wbi_params', side_effect=JobCancelledError('cancel')), \
             self.assertRaises(JobCancelledError):
            crawler._fetch_api_page('12345', 1, 3)
        session.close.assert_called_once()

    def test_bilibili_fallback_does_not_imply_exhaustion(self):
        crawler = BilibiliUPCrawler(self.settings)
        with patch.object(crawler, '_fetch_with_bilibili_api', return_value=None) as api, \
             patch.object(crawler, '_fetch_with_ytdlp', return_value=[{'source_url': 'https://www.bilibili.com/video/BVtest'}]):
            result = crawler.fetch_video_sources('12345', 3)
        api.assert_called_once()
        self.assertEqual(len(result), 1)
        self.assertFalse(crawler.last_list_complete)

    def test_bilibili_explicit_api_end_marks_complete(self):
        crawler = BilibiliUPCrawler(self.settings)
        payload = {'code': 0, 'data': {'list': {'vlist': [{'bvid': 'BVtest', 'title': 'test'}]}, 'page': {'count': 1}}}
        with patch.object(crawler, '_fetch_api_page', return_value=payload):
            result = crawler.fetch_video_sources('12345', 3)
        self.assertEqual(len(result), 1)
        self.assertTrue(crawler.last_list_complete)
