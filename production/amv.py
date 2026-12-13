"""Local-only AMV adapter for the one-shot Skill process (never the Web worker)."""
from __future__ import annotations

import contextlib
import importlib.util
import os
import re
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

from production.qa import qa_video

BUNDLE = Path(__file__).resolve().parents[1] / "integrations" / "amv-mashup"
ARTIFACTS = (
    "guide.json", "edit-list.json", "song-edit.wav", "rough.mp4", "sync-report.json",
    "check-report.json", "qa.json", "score-targets.json", "score-evidence.json",
    "score-report.json", "mashup.mp4", "audience-report.json",
)


@contextlib.contextmanager
def _engine(settings):
    # The unmodified upstream scripts use sibling imports and bare ffmpeg/ffprobe
    # names. Scope both search paths, including those inherited by render_segments.
    if importlib.util.find_spec("numpy") is None:
        raise RuntimeError("混剪需要 NumPy，请安装 requirements/amv.txt。")
    scripts = BUNDLE / "scripts"
    if not (scripts / "beat_edit.py").is_file():
        raise FileNotFoundError("当前安装缺少 AMV 组件，请使用完整的混剪版 Skill。")
    tools = {}
    for name, path in (("ffmpeg", settings.video_ffmpeg_path), ("ffprobe", settings.ffprobe_path)):
        found = shutil.which(str(path))
        if not found or Path(found).stem.lower() != name:
            raise RuntimeError(f"混剪需要标准的 {name} 可执行文件，请配置 PATH 或指定工具路径。")
        tools[name] = Path(found).absolute()
    env = {
        "PATH": os.pathsep.join([*(str(p.parent) for p in tools.values()), os.environ.get("PATH", "")]),
        "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": "",
        "AMV_REVIEW_DIR": str(settings.base_dir / "state" / "amv-reviews"),
    }
    old = {key: os.environ.get(key) for key in env}
    sys.path.insert(0, str(scripts))
    try:
        os.environ.update(env)
        for name, path in tools.items():
            resolved = shutil.which(name)
            if not resolved or not path.samefile(resolved):
                raise RuntimeError(f"混剪工具路径有冲突：{name}，请将 FFmpeg 和 FFprobe 放在同一目录。")
        import beat_edit
        yield beat_edit
    except SystemExit as exc:
        raise RuntimeError(f"混剪引擎未完成：{exc}") from exc
    finally:
        sys.path.remove(str(scripts))
        for key, value in old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _local(path: Path, *, directory=False) -> Path:
    path = path.expanduser().resolve(strict=True)
    if path.drive.startswith("\\\\") or path == path.parent:
        raise ValueError("请选择具体的本地文件或素材文件夹。")
    if not (path.is_dir() if directory else path.is_file()):
        raise ValueError(f"请检查文件或目录类型：{path}")
    return path


def _previous(root, job_id, engine, name):
    if not re.fullmatch(r"beat-[a-z0-9_]{8}", job_id):
        raise ValueError("请使用当前工作区返回的 job_id，不接受路径。")
    job = root / job_id
    if job.resolve() != job or not (job / ".amv-beat-run").is_file():
        raise ValueError("找不到指定的混剪任务，请检查工作区和 job_id。")
    manifest = engine.read(job / "amv-job.json")
    file = job / name
    if not file.is_file() or file.resolve() != file or engine.digest(file) != manifest["hashes"].get(name):
        raise ValueError(f"任务缺少 {name} 或内容已变更，请重新生成。")
    if name == "score-targets.json" and manifest["blocked"]:
        raise ValueError("该视频未通过技术检查，请修复后重新检查。")
    return file


def _prepare(args, settings, engine, job):
    clips = _local(args.clips, directory=True)
    if settings.base_dir.is_relative_to(clips) or (clips / ".amv-beat-run").is_file():
        raise ValueError("请单独指定素材文件夹，不要包含工作区或使用混剪任务目录。")
    if max(args.width, args.height) > 4096 or args.fps > 120:
        raise ValueError("混剪长边上限为 4096，帧率上限为 120。")
    options = SimpleNamespace(
        command="scan" if args.amv_action == "scan" else "run",
        clips=clips, music=_local(args.music), width=args.width, height=args.height, fps=args.fps,
        guide=_local(args.guide) if getattr(args, "guide", None) else None,
        template=BUNDLE / "templates" / "benchmark-arc.json" if args.benchmark else None,
    )
    plan = engine.prepare(options, job)
    if plan:
        engine.verify_plan(plan, job / "song-edit.wav")
    return plan


def _summary(engine, action, job, code, qa):
    paths = {name: job / name for name in ARTIFACTS if (job / name).is_file()}
    blocked = bool(qa and qa["blocking_errors"])
    if blocked:
        code = 2
    result = {"action": action, "job_id": job.name, "job_dir": job, "files": paths, "exit_code": code}
    if "guide.json" in paths:
        guide = engine.read(paths["guide.json"])
        result.update(shots=len(guide["shots"]), attacks=len(guide["suggested_attacks"]))
    if "edit-list.json" in paths:
        plan = engine.read(paths["edit-list.json"])
        result.update(segments=len(plan["segments"]), frames=plan["frames"], fps=plan["fps"],
                      seconds=round(plan["frames"] / plan["fps"], 3),
                      template_status=plan.get("template", {}).get("status"))
    if qa:
        report = engine.read(paths["check-report.json" if action == "check" else "sync-report.json"])
        result.update(timing_status=report["status"], warnings=qa["warnings"],
                      blocking_errors=qa["blocking_errors"], review_required=True)
    if "score-report.json" in paths:
        score = engine.read(paths["score-report.json"])
        result.update(score_status=score["status"], production_score=score.get("production_score"),
                      next_action="fix_media" if blocked else score["next_action"],
                      delivered="mashup.mp4" in paths)
    if "audience-report.json" in paths:
        result["total_score"] = engine.read(paths["audience-report.json"])["total_score"]
    # Only job-owned, immutable inputs may be reused by a later invocation.
    names = {"edit-list.json", "score-targets.json"}
    if action == "score":
        names.add("score-report.json")
    hashes = {key: engine.digest(path) for key, path in paths.items() if key in names}
    engine.save(job / "amv-job.json", {"action": action, "hashes": hashes, "blocked": blocked})
    return result


def run_amv(args, settings, cancelled, progress):
    action = args.amv_action
    root = settings.video_production_dir / "amv"
    if not root.resolve().is_relative_to(settings.base_dir):
        raise ValueError("混剪输出必须位于本次工作区。")
    with _engine(settings) as engine:
        source = None
        if getattr(args, "job", None):
            name = {"score": "score-targets.json", "audience": "score-report.json"}.get(action, "edit-list.json")
            source = _previous(root, args.job, engine, name)
        job = engine.job_dir(root)
        code, video, qa = 0, None, None
        if action in ("scan", "plan", "run"):
            progress("分析本地镜头、动作和音乐重音", 10, None)
            plan = _prepare(args, settings, engine, job)
        elif action == "render":
            progress("核对剪辑单和配乐指纹", 10, None)
            plan = engine.copy_plan(source, job)
        elif action == "check":
            progress("检查现有成片和音乐同步", 10, None)
            video = _local(args.video)
            code = engine.check(SimpleNamespace(video=video, plan=source, clips=None, score_map=None), job)
        elif action == "score":
            evidence = _local(args.evidence) if args.evidence else source.with_name("score-evidence.json")
            code = engine.finish_score(source, evidence, job)
        elif action == "audience":
            code = engine.record_audience(source, args.points, args.reason, job)
        else:
            raise ValueError("未知混剪操作。")

        if action in ("run", "render"):
            progress("FFmpeg 混剪、测量卡点并按需修正", 45, None)
            code = engine.render(job, plan)
            video = job / "rough.mp4"
        if video:
            progress("检查音视频轨、黑帧和静音", 90, None)
            qa = qa_video(video, ffmpeg_path=settings.video_ffmpeg_path, ffprobe_path=settings.ffprobe_path,
                          report_path=job / "qa.json", cancel_requested=cancelled)
        result = _summary(engine, action, job, code, qa)
        progress("混剪任务处理结束", 100, None)
        return result
