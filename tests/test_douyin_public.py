from __future__ import annotations

import copy
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from config import Settings
from downloader.douyin_public import PublicProfile, download_public_media, media_url, page_access_state, public_items, read_public_profile
from infrastructure.cancellation import JobCancelledError, cancellation_scope


ITEM = {'aweme_id': '7600000000000000001', 'create_time': 1785000000,
        'author': {'sec_uid': 'SEC_TEST'}, 'video': {'play_addr': {
            'url_list': ['https://v26-web.douyinvod.com/public-fixture.mp4']}}}


class DouyinPublicTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.settings = Settings(base_dir=self.root, output_dir=self.root/'output',
                                 cache_dir=self.root/'cache', logs_dir=self.root/'logs')

    def test_only_owner_videos_are_selected_not_pinned_images_or_recommendations(self):
        other = {**ITEM, 'author': {'sec_uid': 'OTHER'}}
        entries = [ITEM, other, {**ITEM, 'is_top': 1}, {**ITEM, 'images': [{}]},
                   {**ITEM, 'aweme_id': '../unsafe'}, None]
        self.assertEqual(public_items({'status_code': 0, 'aweme_list': entries}, 'SEC_TEST'), [ITEM])
        self.assertEqual(public_items({'status_code': 2483, 'aweme_list': [ITEM]}, 'SEC_TEST'), [])
        self.assertEqual(public_items({'aweme_list': 'invalid'}, 'SEC_TEST'), [])

    def test_login_button_alone_is_not_a_gate(self):
        self.assertIsNone(page_access_state('登录\n作品\n公开标题'))
        self.assertEqual(page_access_state('登录后查看更多作品'), 'login_boundary')
        self.assertEqual(page_access_state('安全验证\n拖动滑块'), 'verification')

    def _browser(self, body, payload):
        browser = Mock()
        page = browser.new_context.return_value.new_page.return_value
        page.locator.return_value.inner_text.return_value = body
        page.evaluate.return_value = 'Test Browser UA'
        callbacks = {}
        page.on.side_effect = lambda name, callback: callbacks.update({name: callback})
        response = Mock(url='https://www.douyin.com/aweme/v1/web/aweme/post/?sec_user_id=SEC_TEST')
        response.json.return_value = payload
        page.goto.side_effect = lambda *args, **kwargs: callbacks['response'](response)
        manager = Mock()
        manager.__enter__ = Mock(return_value=manager)
        manager.__exit__ = Mock(return_value=False)
        manager.chromium.launch.return_value = browser
        return manager, browser, page

    def test_public_page_returns_partial_list_and_stops_at_login_gate(self):
        manager, browser, page = self._browser('作品\n登录后查看更多作品', {'aweme_list': [ITEM, ITEM]})
        with patch('playwright.sync_api.sync_playwright', return_value=manager):
            result = read_public_profile('SEC_TEST', self.settings, 50)
        self.assertEqual(result.items, [ITEM])
        self.assertTrue(result.login_boundary)
        self.assertEqual(result.observed_count, 1)
        browser.new_context.assert_called_once_with(locale='zh-CN')
        browser.new_context.return_value.add_cookies.assert_not_called()
        page.mouse.wheel.assert_not_called()
        browser.close.assert_called_once()

    def test_verification_stops_even_if_response_contains_some_items(self):
        manager, browser, page = self._browser('请完成验证', {'aweme_list': [ITEM]})
        with patch('playwright.sync_api.sync_playwright', return_value=manager):
            with self.assertRaisesRegex(RuntimeError, '安全验证'):
                read_public_profile('SEC_TEST', self.settings, 1)
        browser.close.assert_called_once()
        page.mouse.wheel.assert_not_called()

    def test_explicit_login_required_is_not_empty_success(self):
        manager, browser, _ = self._browser('登录', {'status_code': 2483, 'status_msg': '用户未登录'})
        with patch('playwright.sync_api.sync_playwright', return_value=manager):
            with self.assertRaisesRegex(RuntimeError, '要求登录'):
                read_public_profile('SEC_TEST', self.settings, 1)
        browser.close.assert_called_once()

    def test_cancel_does_not_launch_a_browser(self):
        with patch('playwright.sync_api.sync_playwright') as launch, cancellation_scope(lambda: True):
            with self.assertRaises(JobCancelledError):
                read_public_profile('SEC_TEST', self.settings, 1)
        launch.assert_not_called()

    def test_media_url_cannot_be_local_or_unrelated(self):
        for url in ['file:///etc/passwd', 'http://localhost/a', 'https://evil.example/a', 'https://douyinvod.com.evil.example/a']:
            item = copy.deepcopy(ITEM)
            item['video']['play_addr']['url_list'] = [url]
            with self.assertRaises(RuntimeError):
                media_url(item)
        self.assertEqual(media_url(ITEM), ITEM['video']['play_addr']['url_list'][0])

    def test_direct_media_reuses_downloader_without_extracting_or_using_saved_login(self):
        manager = Mock()
        manager.__enter__ = Mock(return_value=manager)
        manager.__exit__ = Mock(return_value=False)
        target = self.root/f"{ITEM['aweme_id']}.mp4"
        manager.process_ie_result.side_effect = lambda *args, **kwargs: target.write_bytes(b'fixture')
        settings = replace(self.settings, acquisition_use_login=True, douyin_cookie_file='missing-private-cookie.json')
        with patch('yt_dlp.YoutubeDL', return_value=manager) as factory:
            result = download_public_media(ITEM, PublicProfile([ITEM], 'UA'), settings, self.root)
        self.assertEqual(result, target)
        manager.extract_info.assert_not_called()
        options = factory.call_args.args[0]
        self.assertNotIn('cookiefile', options)
        self.assertNotIn('cookiesfrombrowser', options)
        self.assertEqual(manager.process_ie_result.call_args.args[0]['url'], media_url(ITEM))


if __name__ == '__main__':
    unittest.main()
