"""Headless entry point for the repository and its self-contained Skill archive."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.util
import json
import os
import shutil
import signal
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

SKILL = Path(__file__).resolve().parents[1]
BUNDLED = SKILL / "scripts" / "core"
CORE = BUNDLED if BUNDLED.is_dir() else SKILL.parent.parent


def add_amv(commands):
    actions = commands.add_parser("amv", help="本地素材与音乐卡点混剪，不做语音识别").add_subparsers(
        dest="amv_action", required=True)
    for name, description in (("scan", "扫描镜头和音乐重音"), ("plan", "生成剪辑单，不渲染"),
                              ("run", "自动规划并导出粗剪")):
        cmd = actions.add_parser(name, help=description)
        cmd.add_argument("--clips", type=Path, required=True, help="本地视频素材文件夹")
        cmd.add_argument("--music", type=Path, required=True, help="本地配乐文件")
        cmd.add_argument("--width", type=int, default=1920)
        cmd.add_argument("--height", type=int, default=1080)
        cmd.add_argument("--fps", type=int, default=24)
        cmd.add_argument("--benchmark", action="store_true", help="尝试五段节奏模板")
        if name != "scan":
            cmd.add_argument("--guide", type=Path, help="经检查的镜头和乐句标记 JSON")
    render = actions.add_parser("render", help="复用指定任务的剪辑单，另存粗剪")
    render.add_argument("--job", required=True)
    check = actions.add_parser("check", help="只检查已有视频，不渲染")
    check.add_argument("--video", type=Path, required=True)
    check.add_argument("--job", help="可选：对照已有任务的剪辑单")
    score = actions.add_parser("score", help="核对实际观看证据，满足条件才交付")
    score.add_argument("--job", required=True)
    score.add_argument("--evidence", type=Path, help="已填写的证据表，默认使用原任务的表格")
    audience = actions.add_parser("audience", help="记录用户提供的发布后反馈")
    audience.add_argument("--job", required=True)
    audience.add_argument("--points", type=int, choices=range(11), required=True)
    audience.add_argument("--reason", required=True)


def arguments():
    parser = argparse.ArgumentParser(description="Creator Intelligence · 无需 Web 服务")
    parser.add_argument("--workspace", type=Path, default=Path.cwd() / ".creator-intelligence",
                        help="持久工作区（放在子命令前）；下载文件仍严格使用 --directory")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="本机依赖自检，不联网或安装软件")
    download = commands.add_parser("download", help="仅保存 B 站视频，不做分析")
    download.add_argument("source")
    download.add_argument("--directory", required=True, help="已存在的本机绝对目录")
    download.add_argument("--quality", default="best", help="best/2160/1440/1080/720/480/360")
    research = commands.add_parser("research", help="分析单个视频，或显式选择创作者批量研究")
    research.add_argument("source")
    research.add_argument("--subtitle", type=Path, help="与本地视频配套的 SRT 字幕，可跳过语音识别")
    research.add_argument("--creator", action="store_true", help="创作者主页模式")
    for cmd in (download, research):
        cmd.add_argument("--limit", type=int, default=1)
        cmd.add_argument("--use-saved-login", action="store_true", help="仅本次使用已授权的登录状态")
    commands.add_parser("index", help="从当前工作区研究结果更新本地词法索引")
    search = commands.add_parser("search", help="只查询已有索引")
    search.add_argument("query")
    search.add_argument("--top", type=int, choices=range(1, 21), default=5)
    commands.add_parser("sources", help="列出工作区内已分析视频及原片/字幕状态")
    preview = commands.add_parser("preview", help="仅预览分镜，不合成配音和视频")
    render = commands.add_parser("render", help="文稿或小说口播导出 MP4")
    for cmd in (preview, render):
        cmd.add_argument("text_file", type=Path, help="UTF-8 文稿或小说文件")
        cmd.add_argument("--novel", action="store_true")
        cmd.add_argument("--title", default="")
    render.add_argument("--online-voice", action="store_true", help="允许将正文发送给 Edge TTS")
    clip = commands.add_parser("clip", help="从已有研究视频截取连续片段，保留原声")
    clip.add_argument("video_id", help="从 sources 返回的列表选择")
    clip.add_argument("--seconds", type=int, default=60)
    for cmd in (clip, render):
        cmd.add_argument("--platform", choices=("douyin", "shorts", "xiaohongshu", "square", "bilibili", "youtube"),
                         default="douyin")
        cmd.add_argument("--fps", type=int, choices=(25, 30, 60), default=30)
    briefing = commands.add_parser("briefing", help="每日／每周简讯：按整句旁白拼接实拍或演示视频")
    modes = briefing.add_subparsers(dest="briefing_action", required=True)
    for action, help_text in (("plan", "只核对来源、素材和时间轴"), ("render", "配音并输出待复核 MP4")):
        cmd = modes.add_parser(action, help=help_text)
        cmd.add_argument("manifest", type=Path, help="简讯清单 JSON；素材路径相对于清单目录")
        if action == "render":
            cmd.add_argument("--online-voice", action="store_true", help="允许缺少录音的句子使用 Edge TTS")
    add_amv(commands)
    return parser.parse_args()


def settings_for(args):
    """Keep the one-shot process independent of any running workspace or project .env."""
    if not (CORE / "downloader" / "bilibili_download_only.py").is_file():
        raise FileNotFoundError("缺少核心源码。请使用完整的 creator-intelligence.zip，或从项目内运行。")
    sys.path.insert(0, str(CORE))
    workspace = args.workspace.expanduser().resolve()
    if workspace.is_relative_to(SKILL) or workspace == CORE:
        raise ValueError("请用 --workspace 指定独立的数据文件夹，不要使用 Skill 安装目录或项目根目录。")
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    if CORE != BUNDLED and (CORE / ".env").is_file() and importlib.util.find_spec("dotenv"):
        # Only a source checkout can reuse its tool locations. Never inherit its data or accounts.
        from dotenv import dotenv_values
        tools = dotenv_values(CORE / ".env", interpolate=False)
        for key in ("FFMPEG_PATH", "VIDEO_FFMPEG_PATH", "FFPROBE_PATH", "EDGE_TTS_PATH"):
            if tools.get(key):
                os.environ.setdefault(key, tools[key])
    for name in ("CREATOR_PROGRESS_DB_PATH", "ANALYTICS_DB_PATH", "JOB_DB_PATH",
                 "VIDEO_PRODUCTION_DIR", "LLM_API_KEY", "OPENAI_API_KEY"):
        os.environ.pop(name, None)
    for name, subdir in (("OUTPUT_DIR", "output"), ("CACHE_DIR", "cache"), ("LOGS_DIR", "logs")):
        os.environ[name] = str(workspace / subdir)
    from config import Settings

    settings = Settings(base_dir=workspace, acquisition_use_login=getattr(args, "use_saved_login", False),
                        llm_api_key=None, rag_search_backend="lexical", openclip_allow_download=False,
                        playback_capture_enabled=False)
    if args.command in ("render", "briefing") and not getattr(args, "online_voice", False):
        from dataclasses import replace
        settings = replace(settings, edge_tts_path=None)
    return settings


def doctor(settings):
    from production.script_runtime import script_video_runtime_status
    status = script_video_runtime_status(settings)
    tts = status["tts"]
    installed = {name: importlib.util.find_spec(name) is not None
                 for name in ("yt_dlp", "requests", "PIL", "faster_whisper", "jieba", "numpy")}
    return {
        "python": sys.version.split()[0], "packages": installed,
        "download_ffmpeg": bool(shutil.which(settings.ffmpeg_path)),
        "video_ffmpeg": status["ffmpeg"]["available"],
        "ffprobe": status["ffprobe"]["available"],
        "local_chinese_voice": tts["fallback_available"], "edge_tts_cli": tts["edge_available"],
        "requirements": str(CORE / "requirements"),
    }


def progress(stage, percent, _detail):
    print(json.dumps({"stage": stage, "percent": int(percent)}, ensure_ascii=False),
          file=sys.stderr, flush=True)


class ConsoleJobs:
    """Adapt the same video handlers used by the Web UI to a single CLI call."""

    def __init__(self, cancelled):
        self.cancelled = cancelled
        self.result = None

    def is_cancel_requested(self, _job_id):
        return self.cancelled()

    def update(self, _job_id, **changes):
        if "stage" in changes:
            progress(changes["stage"], changes.get("progress", 0), None)
        if "result" in changes:
            self.result = changes["result"]


def produce(args, settings, cancelled):
    from features.contracts import FeatureJobServices
    from features.video_production.jobs import run_script_video_job, run_video_production_job
    from production.edit_plan import list_production_sources
    from production.script_runtime import media_runtime_status, script_video_runtime_status
    from production.script_video import preview_script_video_plan

    if args.command == "sources":
        return {"sources": list_production_sources(settings)}
    job_id = uuid.uuid4().hex
    if args.command == "clip":
        sources = {item["video_id"]: item for item in list_production_sources(settings)}
        if args.video_id not in sources or not 15 <= args.seconds <= 1800:
            raise ValueError("请从 sources 选择有效视频，并指定 15–1800 秒的时长。")
        source = sources[args.video_id]
        if not (source["source_video_ready"] and source["subtitle_ready"]):
            raise ValueError("截取需要本地原片和时间轴字幕。")
        # Repeating the same target duration must not replace an earlier export.
        os.environ["VIDEO_PRODUCTION_DIR"] = str(settings.video_production_dir / "clips" / job_id)
        runtime = media_runtime_status(settings)
        payload = {"video_id": args.video_id, "target_seconds": args.seconds}
        handler = run_video_production_job
    else:
        with args.text_file.open(encoding="utf-8-sig") as f:
            text = f.read(20001)
        if len(text) > 20000:
            raise ValueError("正文超过 20000 字，请分段处理。")
        payload = {"script": text, "content_mode": "novel" if args.novel else "general", "title": args.title}
        if args.command == "preview":
            return preview_script_video_plan(**payload, settings=settings)
        runtime = script_video_runtime_status(settings)
        if not runtime["tts"]["available"]:
            raise RuntimeError("缺少中文 SAPI 语音；如同意联网配音，请安装 edge-tts 并显式加 --online-voice。")
        handler = run_script_video_job
    if not runtime["available"]:
        raise RuntimeError("请检查 FFmpeg / FFprobe 和字幕滤镜，运行 doctor 查看状态。")
    payload.update(output_mode="mp4", platform=args.platform, fps=args.fps)
    jobs = ConsoleJobs(cancelled)
    services = FeatureJobServices(
        update_progress=lambda _, job, stage, percent, detail: progress(stage, percent, detail),
        file_item=lambda label, path: {"label": label, "path": str(Path(path).resolve())},
    )
    handler(SimpleNamespace(settings=settings, jobs=jobs), job_id, payload, services=services)
    return jobs.result


def research_local(args, settings, cancelled):
    from dataclasses import replace
    from downloader.local import LocalDownloader
    from infrastructure.atomic_io import atomic_write_json
    from pipeline.run import run_acquired_video_pipeline_details

    source = Path(args.source).expanduser().resolve(strict=True)
    subtitle = args.subtitle.resolve(strict=True) if args.subtitle else None
    if not source.is_file() or (subtitle and (not subtitle.is_file() or subtitle.suffix.lower() != ".srt")):
        raise ValueError("请选择本地视频文件，配套字幕须为 SRT 文件。")
    # Don't reuse another video's transcript when two folders contain the same filename.
    key = hashlib.sha256()
    for path in (source, subtitle):
        if path:
            stat = path.stat()
            key.update(f"{path}:{stat.st_size}:{stat.st_mtime_ns}".encode())
    video_id = "local_" + key.hexdigest()[:20]
    metadata = settings.video_cache_dir / video_id / "metadata.json"
    video = replace(LocalDownloader(settings).download(str(source)), video_id=video_id,
                    subtitle_path=subtitle, metadata_path=metadata)
    atomic_write_json(metadata, video.to_dict())
    return run_acquired_video_pipeline_details(video, settings, progress_callback=progress,
                                                cancel_requested=cancelled)



def execute(args, settings, cancelled):
    if args.command == "briefing":
        from production.briefing import run_briefing
        return run_briefing(args, settings, cancelled, progress)
    if args.command == "amv":
        from production.amv import run_amv
        return run_amv(args, settings, cancelled, progress)
    if args.command == "download":
        from downloader.bilibili_download_only import download_bilibili_only
        return download_bilibili_only(args.source, args.directory, args.quality, args.limit,
                                     settings, progress, cancelled)
    if args.command == "research":
        if not 1 <= args.limit <= 200 or (not args.creator and args.limit != 1):
            raise ValueError("--limit 仅用于创作者研究，范围 1–200。")
        if args.creator:
            if args.subtitle:
                raise ValueError("--subtitle 只能用于单个本地视频。")
            from pipeline.batch import run_up_pipeline
            result = run_up_pipeline(args.source, settings, limit=args.limit,
                                     progress_callback=progress, cancel_requested=cancelled)
            return {k: result.get(k) for k in (
                "profile_path", "manifest_path", "success_count", "failure_count", "learning_status",
                "skipped_existing_count", "status_message", "video_outputs",
            )}
        from downloader.local import is_local_path
        if is_local_path(args.source):
            result = research_local(args, settings, cancelled)
        else:
            if args.subtitle:
                raise ValueError("--subtitle 只能用于单个本地视频。")
            from pipeline.run import run_video_pipeline_details
            result = run_video_pipeline_details(args.source, settings, progress_callback=progress,
                                                cancel_requested=cancelled)
        return {"report": result["markdown_path"], "video_id": result["video"].video_id}
    if args.command in ("search", "index"):
        from rag.knowledge_base import build_knowledge_base, search_knowledge_base
        index = settings.knowledge_base_dir / "index.json"
        if args.command == "index":
            if not any(settings.output_dir.glob("*/analysis.json")):
                raise ValueError("工作区没有研究报告，未改动索引。请先执行 research。")
            return {"index": build_knowledge_base(settings.output_dir, index, settings, cancel_requested=cancelled)}
        if not index.is_file():
            raise FileNotFoundError("工作区尚未建立索引。请先执行 index。")
        return {"matches": search_knowledge_base(args.query, index, args.top, settings,
                                                  cancel_requested=cancelled)}
    return produce(args, settings, cancelled)


def main():
    args = arguments()
    requested = False

    def cancel(*_):
        nonlocal requested
        if requested or args.command == "amv":
            raise KeyboardInterrupt
        requested = True

    signal.signal(signal.SIGINT, cancel)
    signal.signal(signal.SIGTERM, cancel)
    try:
        settings = settings_for(args)
        from infrastructure.file_lock import maintenance_lock
        from infrastructure.cancellation import raise_if_cancelled

        def cancelled():
            return requested

        with contextlib.redirect_stdout(sys.stderr):
            if args.command == "doctor":
                result = doctor(settings)
            elif args.command in ("search", "sources", "preview", "download"):
                result = execute(args, settings, cancelled)
            else:
                with maintenance_lock(settings, check=lambda: raise_if_cancelled(cancelled)):
                    result = execute(args, settings, cancelled)
        code = 1 if result.get("failure_count") or result.get("failures") else 0
        if args.command in ("amv", "briefing"):
            code = result["exit_code"]
        reply = {"ok": code == 0, "command": args.command, "workspace": str(settings.base_dir), "result": result}
    except (KeyboardInterrupt, Exception) as exc:
        stopped = requested or isinstance(exc, KeyboardInterrupt)
        error = "任务已取消。" if stopped else str(exc)
        reply = {"ok": False, "command": args.command, "error": error, "type": type(exc).__name__}
        code = 130 if stopped else 1
    print(json.dumps(reply, default=str, ensure_ascii=False), flush=True)
    return code


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
