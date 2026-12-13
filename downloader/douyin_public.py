"""Read owner-matched posts served to a fresh anonymous Douyin web page.

No saved account profiles/cookies, synthetic signatures or verification bypass.
Media downloads reuse yt-dlp, with URLs actually supplied by the public page.
"""
from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from config import Settings
from downloader.yt_dlp_common import apply_yt_dlp_options
from infrastructure.cancellation import raise_if_cancelled


@dataclass
class PublicProfile:
    items: list[dict[str, Any]]
    user_agent: str
    login_boundary: bool = False
    observed_count: int = 0


def public_items(payload: object, sec_uid: str) -> list[dict[str, Any]]:
    if not isinstance(payload, dict) or payload.get("status_code", 0) != 0:
        return []
    result = []
    entries = payload.get("aweme_list")
    for item in entries if isinstance(entries, list) else []:
        if not isinstance(item, dict):
            continue
        author = item.get("author") or {}
        if not isinstance(author, dict) or author.get("sec_uid") != sec_uid:
            continue
        if not re.fullmatch(r"\d{15,20}", str(item.get("aweme_id", ""))):
            continue
        if not isinstance(item.get("video"), dict) or item.get("images"):
            continue
        # Match the existing adapter's default: do not promote pinned items.
        if str(item.get("is_top", "")).lower() in {"1", "true"}:
            continue
        result.append(item)
    return result


def page_access_state(text: str) -> str | None:
    if any(term in text for term in ("请完成验证", "拖动滑块", "安全验证", "验证码验证")):
        return "verification"
    if any(term in text for term in ("登录后查看更多作品", "登录后查看作品", "登录后即可查看")):
        return "login_boundary"
    return None


def read_public_profile(sec_uid: str, settings: Settings, limit: int) -> PublicProfile:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", sec_uid):
        raise ValueError("无效的抖音作者 ID")
    from playwright.sync_api import sync_playwright

    items: dict[str, dict[str, Any]] = {}
    rejection: list[str] = []
    limit = max(1, min(int(limit), 200))
    raise_if_cancelled(None)
    with sync_playwright() as p:
        launch_options: dict[str, Any] = {"headless": True, "timeout": 10000}
        if settings.yt_dlp_proxy:
            launch_options["proxy"] = {"server": settings.yt_dlp_proxy}
        browser = None
        for channel in ("msedge", "chrome", None):
            raise_if_cancelled(None)
            try:
                browser = p.chromium.launch(**launch_options, **({"channel": channel} if channel else {}))
                break
            except Exception:
                continue
        if browser is None:
            raise RuntimeError("匿名主页读取需要本机 Edge/Chrome 或 Playwright Chromium；未启动登录。")
        try:
            context = browser.new_context(locale="zh-CN")
            page = context.new_page()
            page.set_default_timeout(3000)

            def observe(response):
                parsed = urlsplit(response.url)
                if parsed.hostname != "www.douyin.com" or parsed.path != "/aweme/v1/web/aweme/post/":
                    return
                try:
                    payload = response.json()
                except Exception:
                    return
                if isinstance(payload, dict):
                    message = str(payload.get("status_msg") or "")
                    if payload.get("status_code") == 2483 or any(x in message for x in ("请先登录", "用户未登录")):
                        rejection.append("login")
                for item in public_items(payload, sec_uid):
                    items.setdefault(str(item["aweme_id"]), item)

            page.on("response", observe)
            page.goto(f"https://www.douyin.com/user/{sec_uid}", wait_until="domcontentloaded", timeout=20000)
            deadline = time.monotonic() + 25
            idle_rounds = 0
            previous_count = 0
            login_boundary = False
            while time.monotonic() < deadline:
                raise_if_cancelled(None)
                page.wait_for_timeout(500)
                state = page_access_state(page.locator("body").inner_text(timeout=3000))
                if state == "verification":
                    raise RuntimeError("抖音要求安全验证；匿名读取已停止，请在官方页面人工验证。")
                login_boundary = state == "login_boundary" or bool(rejection)
                if items and (login_boundary or len(items) >= limit):
                    break
                if rejection:
                    raise RuntimeError("抖音要求登录后查看作品；未自动登录。")
                idle_rounds = idle_rounds + 1 if len(items) == previous_count else 0
                previous_count = len(items)
                # Normal scrolling only; never continue past an explicit login gate.
                if items and not login_boundary and idle_rounds in (2, 4, 6):
                    page.mouse.wheel(0, 1200)
                if idle_rounds >= 8 and (items or login_boundary):
                    break
            if not items:
                if login_boundary:
                    raise RuntimeError("抖音要求登录后查看作品；未自动登录。")
                raise RuntimeError("匿名网页未返回可确认属于该作者的视频列表；未将空列表视为学习完成。")
            selected = sorted(items.values(), key=lambda x: int(x.get("create_time") or 0), reverse=True)
            return PublicProfile(selected[:limit], page.evaluate("navigator.userAgent"), login_boundary, len(items))
        finally:
            browser.close()


def media_url(item: dict[str, Any]) -> str:
    video = item.get("video") or {}
    for field in ("play_addr", "play_addr_h264"):
        address = video.get(field)
        for value in address.get("url_list", []) if isinstance(address, dict) else []:
            if not isinstance(value, str):
                continue
            parsed = urlsplit(value)
            host = parsed.hostname or ""
            if parsed.scheme == "https" and (host.endswith(".douyinvod.com") or host == "www.douyin.com"):
                return value
    raise RuntimeError("该公开视频未返回受支持的媒体地址；不尝试推测或绕过访问权限。")


def download_public_media(item: dict[str, Any], profile: PublicProfile, settings: Settings, directory: Path,
                          progress: Callable[[str], None] | None = None) -> Path:
    import yt_dlp

    identity = str(item["aweme_id"])
    if not re.fullmatch(r"\d{15,20}", identity):
        raise ValueError("无效的抖音视频 ID")
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / f"{identity}.mp4"
    if destination.is_file() and destination.stat().st_size and not settings.overwrite_cache:
        return destination
    deadline = time.monotonic() + 180
    last_report = 0.0

    def bounded_progress(status):
        nonlocal last_report
        raise_if_cancelled(None)
        now = time.monotonic()
        if now > deadline:
            raise RuntimeError("匿名视频下载超过 180 秒；已保留分片，下次可重试。")
        if progress and now - last_report >= 1:
            total = status.get("total_bytes") or status.get("total_bytes_estimate")
            done = status.get("downloaded_bytes") or 0
            progress(f"已下载 {done / 1048576:.1f} MB" + (f" / {total / 1048576:.1f} MB" if total else ""))
            last_report = now

    options = apply_yt_dlp_options({"quiet": True, "noprogress": True, "retries": 1, "socket_timeout": 15,
        "outtmpl": str(destination), "progress_hooks": [bounded_progress],
        "http_headers": {"User-Agent": profile.user_agent, "Referer": "https://www.douyin.com/"}},
        replace(settings, acquisition_use_login=False), "douyin")
    raise_if_cancelled(None)
    with yt_dlp.YoutubeDL(options) as ydl:
        ydl.process_ie_result({"id": identity, "title": str(item.get("desc") or identity),
            "url": media_url(item), "ext": "mp4", "http_headers": options["http_headers"]}, download=True)
    if not destination.is_file() or not destination.stat().st_size:
        raise RuntimeError("公开视频下载未产生完整文件。")
    return destination
