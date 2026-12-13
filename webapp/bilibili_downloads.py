"""Local media-export API and worker. The research worker cannot claim this queue."""
from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
import threading
from dataclasses import replace
from http import HTTPStatus
from pathlib import Path

from config import Settings
from downloader.access_policy import access_issue
from downloader.bilibili_download_only import (
    destination_root, download_bilibili_only, download_source, validate_options,
)
from infrastructure.cancellation import JobCancelledError, raise_if_cancelled
from infrastructure.file_lock import maintenance_lock
from infrastructure.jobs import JobQueueFullError, JobStore, LocalJobRunner
from infrastructure.resources import get_resource_manager

API = "/api/downloads/bilibili"
SERVICE = "bilibili-media-export-v1"
LEGACY_MODE = "bilibili_download"
SEPARATED = "下载已独立。请从左侧「B站视频下载」重新提交；不会转为分析任务。"
_picker_lock = threading.Lock()
logger = logging.getLogger(__name__)


def choose_directory() -> str:
    # Tk has its own main-thread event loop. Do not share it between HTTP threads.
    if not _picker_lock.acquire(blocking=False):
        raise ValueError("文件夹选择窗口已打开。")
    try:
        process = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("download_folder_picker.py"))],
            capture_output=True, timeout=180, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if process.returncode != 0:
            raise ValueError("无法打开系统文件夹选择器，请手动填写已有目录的绝对路径。")
        return json.loads(process.stdout)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("目录选择已超时，可重新选择或直接粘贴路径。") from exc
    finally:
        _picker_lock.release()


def export_request(payload: dict) -> dict:
    if set(payload) - {"source", "directory", "quality", "limit", "use_saved_login"}:
        raise ValueError("下载接口只接受来源、保存目录、清晰度、数量和本次登录选项。")
    source = download_source(payload.get("source", ""))
    directory = destination_root(payload.get("directory", ""))
    quality, limit = payload.get("quality", "best"), payload.get("limit", 10)
    validate_options(quality, limit)
    return {"source": source, "directory": str(directory), "quality": quality, "limit": limit,
            "use_saved_login": payload.get("use_saved_login") is True}


class DownloadQueue:
    def __init__(self, settings: Settings):
        self.settings = settings
        path = settings.cache_dir / "bilibili_downloads" / "queue.sqlite3"
        if path.resolve() == settings.job_database_path.resolve():
            raise ValueError("下载队列与研究队列不能共用同一个数据库。")
        self.store = JobStore(path, schema_version="1", history_limit=settings.job_history_limit,
                              log_limit=settings.job_log_limit, queue_capacity=settings.job_queue_capacity)
        # A single dedicated worker serializes exports to the same folder.
        self.runner = LocalJobRunner(self.store, self._run, worker_count=1)
        self.runner.start(recover=True)

    def submit(self, payload: dict) -> dict:
        job = self.store.create(export_request(payload))
        self.runner.notify()
        return job

    def _run(self, job_id: str) -> None:
        params = self.store.get(job_id)["payload"]
        settings = replace(self.settings, acquisition_use_login=params["use_saved_login"])

        def cancelled():
            return self.store.is_cancel_requested(job_id)

        def progress(stage, percent, message):
            raise_if_cancelled(cancelled)
            detail = getattr(message, "progress_meta", None)
            updates = {} if detail else {"log": str(message)}
            self.store.update(job_id, stage=stage, progress=percent, progress_detail=detail, **updates)

        try:
            self.store.update(job_id, status="running", stage="准备下载", progress=1,
                              log=f"目标目录：{params['directory']}")
            with maintenance_lock(settings, exclusive=False, check=lambda: raise_if_cancelled(cancelled)), \
                 get_resource_manager(settings).lease("network_io", owner=f"bili-export:{job_id}", cancel_requested=cancelled):
                result = download_bilibili_only(params["source"], params["directory"], params["quality"],
                                                params["limit"], settings, progress, cancelled)
            raise_if_cancelled(cancelled)
            self.store.update(job_id, status="done", stage="部分完成" if result["failures"] else "下载完成",
                              progress=100, progress_detail=None, result=result, log="已核对最终文件位置。")
        except JobCancelledError:
            self.store.update(job_id, status="cancelled", stage="已取消", progress_detail=None,
                              log="下载已取消；已完成的视频仍保留在选定目录中。")
        except Exception as exc:
            logger.exception("Bilibili media export %s failed", job_id)
            issue = access_issue(exc, "bilibili")
            error = issue["message"] if issue else str(exc)
            self.store.update(job_id, status="failed", stage="下载失败", progress_detail=None, error=error, log=error)


def handle_download_request(handler, state, path: str, method: str) -> bool:
    if path != API and not path.startswith(API + "/"):
        return False
    tail = path[len(API):]
    try:
        if not tail and method == "GET":
            handler._send_json({"service": SERVICE, "jobs": state.downloads.store.list()})
        elif not tail and method == "POST":
            payload = handler._read_json(max_bytes=16384)
            handler._send_json(state.downloads.submit(payload), HTTPStatus.CREATED)
        elif tail == "/folder" and method == "POST":
            handler._read_json(max_bytes=1024)
            handler._send_json({"directory": choose_directory()})
        elif (match := re.fullmatch(r"/([0-9a-f]{12})(/cancel)?", tail)) and (
            (not match[2] and method == "GET") or (match[2] and method == "POST")
        ):
            store = state.downloads.store
            job = store.request_cancel(match[1]) if match[2] else store.get(match[1])
            handler._send_json(job or {"error": "没有此下载记录。"}, HTTPStatus.OK if job else HTTPStatus.NOT_FOUND)
        else:
            handler._send_json({"error": "下载接口不存在。"}, HTTPStatus.NOT_FOUND)
    except JobQueueFullError as exc:
        handler._send_json({"error": str(exc)}, HTTPStatus.TOO_MANY_REQUESTS)
    except (ValueError, OSError) as exc:
        handler._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
    return True
