"""Bilibili media export. No research pipeline, model or knowledge-store dependency."""
from __future__ import annotations

import os
import re
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from config import Settings
from downloader.access_policy import access_issue
from downloader.bilibili import VIDEO_EXTS, BilibiliDownloader, normalize_bilibili_url
from downloader.bilibili_common import apply_yt_dlp_auth_options
from downloader.bilibili_up import BilibiliUPCrawler, is_bilibili_up_source, normalize_up_url
from infrastructure.cancellation import JobCancelledError, cancellation_scope, raise_if_cancelled
from infrastructure.progress import DownloadProgressMessage

QUALITIES = {"best", "2160", "1440", "1080", "720", "480", "360"}
MEDIA_ID = re.compile(r"(BV[0-9A-Za-z]+)(?:_p([1-9]\d*))?")
Progress = Callable[[str, int, str], None]


def download_source(source: str) -> str:
    if not isinstance(source, str) or not source.strip():
        raise ValueError("请输入 B站视频链接、BV 号或 UP 主主页。")
    if is_bilibili_up_source(source):
        return normalize_up_url(source)
    url = normalize_bilibili_url(source)
    parts = urlsplit(url)
    if (parts.hostname == "b23.tv" and parts.path.strip("/")) or re.fullmatch(
        r"/video/(?:BV[0-9a-zA-Z]+|av\d+)/?", parts.path
    ):
        return url
    raise ValueError("此入口只下载 B站投稿视频或 UP 主的投稿；不支持番剧、合集或其他平台。")


def destination_root(value: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("请先选择保存文件夹，或填写它的本机绝对路径。")
    root = Path(value.strip().removeprefix('"').removesuffix('"'))
    if not root.is_absolute() or root.drive.startswith("\\\\") or not root.is_dir():
        raise ValueError("保存目录必须是已存在的本机绝对路径；不会改存到默认目录。")
    return root.resolve(strict=True)


def validate_options(quality: str, limit: int) -> None:
    if not isinstance(quality, str) or quality not in QUALITIES:
        raise ValueError("不支持的清晰度上限。")
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("批量数量必须是 1 到 200 的整数。")


def _final_file(path: Path, root: Path, stem: str) -> Path:
    if (path.is_symlink() or not path.is_file() or path.stat().st_size <= 0
            or path.resolve().parent != root or path.stem != stem
            or path.suffix.lower() not in VIDEO_EXTS):
        raise ValueError(f"没有在指定目录确认有效的最终视频文件：{path}；不会标记下载成功。")
    return path.resolve(strict=True)


def _download_one(downloader: BilibiliDownloader, url: str, root: Path, quality: str) -> tuple[Path, bool]:
    # probe() only reads metadata. Do NOT call download(), which uses research
    # caches and can intentionally save just the official subtitles.
    info = downloader.probe(download_source(url))
    match = MEDIA_ID.fullmatch(str(info.get("id") or ""))
    if not match:
        raise ValueError("未解析出 B站投稿的 BV 号或分 P 编号。")
    video_url = normalize_bilibili_url(match[1]) + (f"?p={match[2]}" if match[2] else "")
    stem = f"{match[0]}-{quality if quality == 'best' else quality + 'p'}"
    for ext in sorted(VIDEO_EXTS):
        target = root / (stem + ext)
        if target.exists() or target.is_symlink():
            return _final_file(target, root, stem), True

    import yt_dlp
    from yt_dlp.utils import expand_path, sanitize_path

    # yt-dlp expands environment variables in paths.home. Keep user-selected
    # Windows folder names literal, including percent and dollar signs.
    home = str(root)
    if os.name == "nt":
        home = home.replace("%", "%%").replace("$", "$$")
    if Path(sanitize_path(expand_path(home))) != root:
        raise ValueError("下载器不能原样使用此目录名；请改选目录，不会改存到其他位置。")
    final_paths: list[Path] = []
    selector = "bv*+ba/best" if quality == "best" else f"bv*[height<={quality}]+ba/b[height<={quality}]"
    options = {
        "format": selector, "merge_output_format": "mp4", "noplaylist": True,
        "paths": {"home": home}, "outtmpl": stem + ".%(ext)s",
        "overwrites": False, "writesubtitles": False, "writeautomaticsub": False,
        "post_hooks": [lambda name: final_paths.append(Path(name))],
        "quiet": True, "noprogress": True,
    }
    apply_yt_dlp_auth_options(options, downloader.settings)
    downloader._run_ytdlp_download(yt_dlp, options, video_url)
    if not final_paths:
        raise RuntimeError(f"下载器未返回合并后的文件；请检查 FFmpeg 和目录 {root}。")
    return _final_file(final_paths[-1], root, stem), False


def download_bilibili_only(source: str, destination: str, quality: str, limit: int,
                           settings: Settings, progress: Progress, cancelled: Callable[[], bool]) -> dict:
    source = download_source(source)
    root = destination_root(destination)
    validate_options(quality, limit)
    raise_if_cancelled(cancelled)
    try:
        with tempfile.TemporaryFile(dir=root, prefix=".bili-write-check-"):
            pass
    except OSError as exc:
        raise ValueError(f"指定目录不可写：{root}；未开始下载。") from exc

    progress("准备下载", 4, f"保存位置：{root}（直接写入此文件夹）。")
    with cancellation_scope(cancelled):
        if is_bilibili_up_source(source):
            seeds = BilibiliUPCrawler(settings).fetch_video_sources(source, limit, use_cache=False)
            urls = [item["source_url"] for item in seeds if item.get("source_url")]
        else:
            urls = [source]
        if not urls:
            raise ValueError("未找到可下载的视频。")

        downloader = BilibiliDownloader(settings)
        downloaded, skipped, failures = [], [], []
        first_error = None
        for index, url in enumerate(urls):
            raise_if_cancelled(cancelled)
            base = 8 + int(88 * index / len(urls))
            progress("解析视频", base, f"正在处理 {index + 1}/{len(urls)}：{url}")
            last_update, high_water = -float("inf"), 0.0

            def transfer(status: dict) -> None:
                nonlocal last_update, high_water
                now = time.monotonic()
                if now - last_update < 0.8 and status.get("status") != "finished":
                    return
                last_update = now
                size = status.get("downloaded_bytes") or 0
                total = status.get("total_bytes") or status.get("total_bytes_estimate") or 0
                high_water = max(high_water, min(0.95, size / total)) if total else high_water
                progress("下载媒体", base + int(88 * high_water / len(urls)), DownloadProgressMessage(
                    f"正在下载第 {index + 1}/{len(urls)} 个视频", downloaded_bytes=size, total_bytes=total,
                    speed_bytes_per_second=status.get("speed"), eta_seconds=status.get("eta"),
                    status=status.get("status") or "downloading",
                ))

            try:
                with cancellation_scope(cancelled, yt_dlp_progress=transfer):
                    path, existed = _download_one(downloader, url, root, quality)
                (skipped if existed else downloaded).append(str(path))
                progress("文件已确认", 8 + int(88 * (index + 1) / len(urls)), str(path))
            except JobCancelledError:
                raise
            except Exception as exc:
                raise_if_cancelled(cancelled)
                issue = access_issue(exc, "bilibili")
                failures.append({"source": url, "error": issue["message"] if issue else str(exc)})
                if first_error is None:
                    first_error = exc
        if first_error is not None and not downloaded and not skipped:
            raise first_error
        return {"downloaded": downloaded, "skipped": skipped, "failures": failures,
                "destination": str(root), "quality": quality}
