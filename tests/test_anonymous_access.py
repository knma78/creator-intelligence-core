from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from config import Settings
from downloader.access_policy import access_issue
from downloader.bilibili_common import apply_yt_dlp_auth_options, load_bilibili_cookie_dict, load_bilibili_cookie_jar
from downloader.bilibili import is_bilibili_url, normalize_bilibili_url
from downloader.bilibili_collection import is_bilibili_collection_url
from downloader.bilibili_up import is_bilibili_up_source, normalize_up_url
from downloader.douyin_adapter import DouyinAdapter
from downloader.platform_auth import get_platform_auth_status, import_platform_cookies
from downloader.social import SocialVideoDownloader
from downloader.yt_dlp_common import apply_yt_dlp_options
from models import Video
from pipeline.acquire import acquire_video_details
from webapp.server import AppState, _run_job


class AnonymousAccessTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        self.settings = Settings(base_dir=root, output_dir=root/'output', cache_dir=root/'cache', logs_dir=root/'logs')

    def test_saved_session_is_not_used_without_explicit_opt_in(self):
        self.assertFalse(self.settings.acquisition_use_login)
        for platform, domain, name in [('bilibili', '.bilibili.com', 'SESSDATA'), ('youtube', '.youtube.com', 'LOGIN_INFO')]:
            status = import_platform_cookies(platform, f'# Netscape HTTP Cookie File\n{domain}\tTRUE\t/\tTRUE\t2147483647\t{name}\tprivate-session\n', self.settings)
            self.assertTrue(status['ready'])
            self.assertFalse(status['login_in_use'])
        options = {}
        apply_yt_dlp_auth_options(options, self.settings)
        self.assertNotIn('cookiefile', options)
        self.assertEqual(load_bilibili_cookie_dict(self.settings), {})
        self.assertNotIn('cookiefile', apply_yt_dlp_options({}, self.settings, 'youtube'))
        active = replace(self.settings, acquisition_use_login=True)
        apply_yt_dlp_auth_options(options, active)
        self.assertIn('cookiefile', options)
        self.assertEqual(load_bilibili_cookie_dict(active)['SESSDATA'], 'private-session')
        self.assertIn('cookiefile', apply_yt_dlp_options({}, active, 'youtube'))

    def test_default_status_is_anonymous_not_a_requirement(self):
        status = get_platform_auth_status('bilibili', self.settings)
        self.assertEqual(status['state'], 'anonymous')
        self.assertIn('默认匿名', status['message'])

    def test_bilibili_browser_setting_requests_tool_login_instead_of_claiming_ready(self):
        settings = replace(self.settings, bilibili_cookies_from_browser='chrome')
        status = get_platform_auth_status('bilibili', settings)
        self.assertFalse(status['ready'])
        self.assertEqual(status['state'], 'anonymous')
        self.assertIn('登录B站', status['message'])

    def test_invalid_saved_cookie_status_explains_relogin(self):
        from downloader.platform_auth import manual_cookie_path
        path = manual_cookie_path('bilibili', self.settings)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('# Netscape HTTP Cookie File\n', encoding='utf-8')
        status = get_platform_auth_status('bilibili', self.settings)
        self.assertFalse(status['ready'])
        self.assertIn('Cookie 无效', status['message'])
        self.assertIn('重新登录', status['message'])

    def test_official_links_and_saved_cookie_scope_are_preserved(self):
        for url in ('https://www.bilibili.com/video/BVexample',
                    'https://space.bilibili.com/123456/video',
                    'https://b23.tv/example'):
            self.assertTrue(is_bilibili_url(url))
            self.assertEqual(normalize_bilibili_url(url), url)
        self.assertEqual(normalize_bilibili_url('BVexample'),
                         'https://www.bilibili.com/video/BVexample')
        self.assertTrue(is_bilibili_up_source('https://space.bilibili.com/123456/video'))
        self.assertEqual(normalize_up_url('123456'), 'https://space.bilibili.com/123456/video')
        self.assertTrue(is_bilibili_collection_url('https://www.bilibili.com/bangumi/play/ss12345'))
        fixture = '# Netscape HTTP Cookie File\n.bilibili.com\tTRUE\t/\tTRUE\t2147483647\tSESSDATA\tfixture-session\n'
        import_platform_cookies('bilibili', fixture, self.settings)
        self.assertEqual(len(load_bilibili_cookie_jar(self.settings)), 0)
        jar = load_bilibili_cookie_jar(replace(self.settings, acquisition_use_login=True))
        cookie = next(iter(jar))
        self.assertEqual(cookie.domain, '.bilibili.com')
        self.assertEqual(cookie.path, '/')
        self.assertTrue(cookie.secure)

    def test_anonymous_skips_broken_cookie_files_and_browser_accounts(self):
        settings = replace(self.settings, yt_dlp_cookie_file='missing-cookie.txt', yt_dlp_cookies_from_browser='chrome', bilibili_cookies_from_browser='edge')
        for platform in ['youtube', 'douyin', 'xiaohongshu']:
            options = apply_yt_dlp_options({'cookiefile': 'old', 'cookiesfrombrowser': ('chrome',)}, settings, platform)
            self.assertNotIn('cookiefile', options)
            self.assertNotIn('cookiesfrombrowser', options)
        options = {'cookiefile': 'old'}
        apply_yt_dlp_auth_options(options, settings)
        self.assertNotIn('cookiefile', options)
        self.assertNotIn('cookiesfrombrowser', options)

    def test_public_video_is_acquired_before_permission_probe(self):
        media = self.settings.base_dir/'public.mp4'
        media.write_bytes(b'fixture')
        video = Video('https://www.bilibili.com/video/BVpublic', 'bilibili', 'BVpublic', 'Public', video_path=media)
        registry = Mock()
        registry.resolve.return_value = video
        with patch('pipeline.acquire.get_video_source_registry', return_value=registry), patch('pipeline.acquire.BilibiliEntitlementService') as permissions:
            result = acquire_video_details(video.source_url, self.settings)
        permissions.assert_not_called()
        registry.resolve.assert_called_once_with(video.source_url, self.settings)
        self.assertFalse(result.assessment.evidence.get('saved_login_used'))

    def test_douyin_single_video_does_not_use_login_adapter_when_anonymous(self):
        downloader = SocialVideoDownloader('douyin', self.settings)
        with patch('downloader.social.DouyinAdapter') as adapter, patch.object(downloader, '_extract_info', side_effect=RuntimeError('public extractor attempted')) as public:
            with self.assertRaisesRegex(RuntimeError, 'public extractor attempted'):
                downloader.download('https://www.douyin.com/video/7123456789012345678')
        adapter.assert_not_called()
        public.assert_called_once()

    def test_douyin_anonymous_profile_uses_public_page_without_saved_cookies(self):
        from downloader.douyin_public import PublicProfile
        adapter = DouyinAdapter(self.settings)
        item = {'aweme_id': '7600000000000000001', 'author': {'sec_uid': 'SEC_TEST'}, 'video': {}}
        media = self.settings.base_dir/'fixture.mp4'
        media.write_bytes(b'fixture')
        with patch('downloader.douyin_adapter.load_douyin_cookies') as saved, \
             patch.object(SocialVideoDownloader, 'download') as single, \
             patch.object(adapter, '_run_adapter') as run, \
             patch('downloader.douyin_public.read_public_profile', return_value=PublicProfile([item], 'UA', True, 17)) as listing, \
             patch('downloader.douyin_public.download_public_media', return_value=media):
            videos = adapter.download('https://www.douyin.com/user/SEC_TEST?from_tab_name=main&vid=7600000000000000001')
        saved.assert_not_called()
        single.assert_not_called()
        run.assert_not_called()
        listing.assert_called_once_with('SEC_TEST', self.settings, 1)
        self.assertEqual(videos[0].video_id, 'DY_7600000000000000001')
        self.assertFalse(videos[0].extra_metadata['saved_login_used'])
        self.assertIn('登录后查看更多', adapter.last_warning)

    def test_anonymous_adapter_subprocess_is_noninteractive_and_bounded(self):
        import subprocess
        adapter = DouyinAdapter(self.settings)
        root = self.settings.base_dir
        with patch.dict('os.environ', {'DOUYIN_COOKIE': 'private', 'DOUYIN_PATH': 'outside', 'DOUYIN_THREAD': '99'}), \
             patch('downloader.douyin_adapter.subprocess.run', return_value=Mock(returncode=0, stdout='', stderr='')) as run:
            adapter._run_adapter(root/'config.yml', {}, root)
            options = run.call_args.kwargs
            self.assertEqual(options['stdin'], subprocess.DEVNULL)
            self.assertEqual(options['timeout'], 60)
            self.assertNotIn('DOUYIN_PATH', options['env'])
            self.assertNotIn('DOUYIN_THREAD', options['env'])
            self.assertFalse(options['env'].get('DOUYIN_COOKIE'))

    def test_adapter_surfaces_explicit_auth_rejection_even_on_zero_exit(self):
        adapter = DouyinAdapter(self.settings)
        root = self.settings.base_dir
        output = 'Download failed: login required (status_code=2483) at /post/: 请先登录'
        with patch('downloader.douyin_adapter.subprocess.run', return_value=Mock(returncode=0, stdout=output, stderr='')):
            with self.assertRaises(RuntimeError) as raised:
                adapter._run_adapter(root/'config.yml', {}, root)
        self.assertEqual(access_issue(raised.exception, 'douyin')['category'], 'login_required')

    def test_adapter_generic_cookie_warning_is_not_proof_of_login_requirement(self):
        adapter = DouyinAdapter(self.settings)
        root = self.settings.base_dir
        with patch('downloader.douyin_adapter.subprocess.run', return_value=Mock(returncode=1, stdout='Cookies may be invalid or incomplete', stderr='Network error')):
            with self.assertRaises(RuntimeError) as raised:
                adapter._run_adapter(root/'config.yml', {}, root)
        self.assertIsNone(access_issue(raised.exception, 'douyin'))

    def test_empty_profile_response_reports_block_without_requiring_login(self):
        adapter = DouyinAdapter(self.settings)
        root = self.settings.base_dir
        output = ('Douyin API request exhausted: error=Empty 200 response for /aweme/v1/web/user/profile/other/\n'
                  'Failed to get user info: sec_uid=SEC_TEST')
        with patch('downloader.douyin_adapter.subprocess.run', return_value=Mock(returncode=0, stdout='', stderr=output)):
            with self.assertRaises(RuntimeError) as raised:
                adapter._run_adapter(root/'config.yml', {}, root)
        issue = access_issue(raised.exception, 'douyin')
        self.assertEqual(issue['category'], 'access_blocked')
        self.assertFalse(issue['login_required'])
        state = AppState(self.settings)
        self.addCleanup(state.close)
        job = state.jobs.create({'source': 'https://www.douyin.com/user/SEC_TEST', 'mode': 'up'})
        with patch('webapp.server.run_up_pipeline', side_effect=raised.exception):
            _run_job(state, job['id'])
        result = state.jobs.get(job['id'])
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['result']['access_issue']['category'], 'access_blocked')
        self.assertNotIn('Traceback', result['error'])

    def test_access_failure_categories_are_evidence_based(self):
        for text, category in [('Sign in to view', 'login_required'), ('HTTP Error 401', 'login_required'),
                               ('Sign in to confirm you are not a bot', 'verification_required'),
                               ('HTTP Error 412', 'access_blocked'), ('HTTP Error 403', 'access_blocked'),
                               ('HTTP Error 429', 'rate_limited'), ('429 Client Error', 'rate_limited'),
                               ('401 Client Error', 'login_required'), ('premium members only', 'login_required')]:
            with self.subTest(text=text):
                issue = access_issue(RuntimeError(text), 'youtube')
                self.assertEqual(issue['category'], category)
                self.assertEqual(issue['login_required'], category == 'login_required')
        for text in ['ConnectionResetError(10054)', 'Read timed out', 'HTTP Error 404', 'missing ffmpeg', 'cookie file does not exist']:
            self.assertIsNone(access_issue(RuntimeError(text), 'bilibili'))

    def test_suggested_login_in_wrapper_is_not_an_observed_requirement(self):
        outer = RuntimeError('这可能是图文内容，或视频需要登录后访问。')
        outer.__cause__ = RuntimeError('No video formats found')
        self.assertIsNone(access_issue(outer, 'douyin'))

    def test_worker_attempts_acquisition_then_reports_observed_login_restriction(self):
        state = AppState(self.settings)
        self.addCleanup(state.close)
        for opted_in in [False, True, 'false']:
            job = state.jobs.create({'source': 'https://www.youtube.com/watch?v=public', 'mode': 'video', 'use_saved_login': opted_in})
            with patch('webapp.server.run_video_pipeline_details', side_effect=RuntimeError('Sign in to view')) as acquire:
                _run_job(state, job['id'])
            acquire.assert_called_once()
            self.assertEqual(acquire.call_args.args[1].acquisition_use_login, opted_in is True)
            result = state.jobs.get(job['id'])
            self.assertEqual(result['result']['access_issue']['category'], 'login_required')
            self.assertEqual(result['status'], 'failed')
        self.assertFalse(state.settings.acquisition_use_login)
