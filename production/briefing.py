"""Render local, narration-led briefings independently of slideshows and AMV grading."""
from __future__ import annotations

import hashlib
import math
import os
import shutil
import tempfile
import wave
from fractions import Fraction
from functools import lru_cache
from pathlib import Path

from infrastructure.atomic_io import atomic_write_json, atomic_write_text
from infrastructure.cancellation import raise_if_cancelled
from production.briefing_plan import FPS, HEIGHT, WIDTH, build_timeline, read_brief
from production.captions import write_ass, write_srt
from production.qa import probe_media, qa_video
from production.script_video import _run_cancellable_process, _synthesize_tts

RATE = 48_000
VOICE = "zh-CN-XiaoxiaoNeural"


def _stream(info, kind):
    return next((s for s in info.get("streams", []) if s.get("codec_type") == kind
                 and not s.get("disposition", {}).get("attached_pic")), {})


def _duration(path, kind, settings):
    info = probe_media(path, settings.ffprobe_path, local_only=True)
    stream = _stream(info, kind)
    seconds = float(stream.get("duration") or info.get("format", {}).get("duration") or 0)
    if not stream or not math.isfinite(seconds) or seconds <= 0:
        raise ValueError(f"{path.name} 缺少有效的 {kind} 轨道或时长。")
    return seconds


def _ffmpeg(settings, job, cancelled, progress):
    executable = shutil.which(settings.video_ffmpeg_path)
    if not executable:
        raise RuntimeError("简讯渲染需要完整的 FFmpeg。")

    def run(label, percent, *args, timeout=240, announce=True):
        raise_if_cancelled(cancelled)
        if announce:
            progress(label, percent, None)
        command = [executable, "-nostdin", "-hide_banner", "-v", "error", "-xerror", "-n",
                   "-protocol_whitelist", "file", *map(str, args)]
        code, _, error = _run_cancellable_process(
            command, cwd=job, cancel_requested=cancelled, cancel_message="简讯已取消。",
            timeout_seconds=timeout, timeout_message=f"{label} 超时。",
            heartbeat_callback=lambda s: progress(f"{label}（已运行 {s} 秒）", percent, None))
        if code:
            raise RuntimeError(f"{label} 失败：{error[-700:]}")

    return run


def _speech_file(sentence, part, settings, cancelled, run, label, percent):
    """Cache by full spoken sentence: splitting/changing subtitles never drives TTS."""
    raw = sentence["audio"]
    engine = "recording"
    cache = None
    if raw is None:
        engine = "edge-tts" if settings.edge_tts_path else "windows-sapi"
        key = hashlib.sha256(f"v1\0{engine}\0{VOICE}\0{sentence['spoken']}".encode()).hexdigest()
        cache = settings.cache_dir / "briefing" / f"{key}.wav"
        if not cache.resolve().is_relative_to(settings.base_dir):
            raise ValueError("配音缓存必须位于工作区内。")
        if cache.is_file():
            return cache, engine, None
        script = atomic_write_text(part.with_suffix(".txt"), sentence["spoken"])
        raw = part.with_suffix(".mp3")
        used = _synthesize_tts(script, raw, part.with_suffix(".vtt"), settings=settings, voice=VOICE,
                               rate="+0%", cancel_requested=cancelled)
        if used != engine:
            raise RuntimeError(f"{label}：在线语音不可用，已停止以避免混用两种音色。可改用整期离线配音。")
    run(label, percent, "-i", raw, "-map", "0:a:0", "-af", "loudnorm=I=-16:LRA=9:TP=-1.5",
        "-ar", RATE, "-ac", 1, "-c:a", "pcm_s16le", part, announce=False)
    return part, engine, cache


def _narrate(brief, job, scratch, settings, cancelled, progress, run):
    sentences = [sentence for item in brief["items"] for sentence in item["sentences"]]
    with wave.open(str(job / "narration.wav"), "wb") as out:
        out.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        for i, sentence in enumerate(sentences, 1):
            raise_if_cancelled(cancelled)
            label = f"整句配音与响度统一 {i}/{len(sentences)}"
            percent = 5 + int(30 * i / len(sentences))
            progress(label, percent, None)
            path, engine, cache = _speech_file(sentence, scratch / f"voice-{i}.wav", settings,
                                               cancelled, run, label, percent)
            with wave.open(str(path), "rb") as segment:
                if segment.getparams()[:3] != (1, 2, RATE):
                    raise ValueError(f"{label}：配音格式不正确。")
                count, audible = 0, False
                while block := segment.readframes(RATE):
                    raise_if_cancelled(cancelled)
                    count += len(block) // 2
                    audible = audible or any(abs(x) > 128 for x in memoryview(block).cast("h"))
                    out.writeframesraw(block)
                if not audible or count != segment.getnframes():
                    raise ValueError(f"{label}：配音静音或不完整。")
            if cache:
                cache.parent.mkdir(parents=True, exist_ok=True)
                path.replace(cache)
            sentence.update(seconds=count / RATE, timing=engine)


def _pictures(plan, job, scratch, settings, cancelled, run):
    # Keep each invocation bounded even for hundreds of clips on Windows.
    parts = ["ffconcat version 1.0"]
    shots = plan["shots"]
    scale = (f"fps={FPS},scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase:flags=lanczos,"
             f"crop={WIDTH}:{HEIGHT},setsar=1,format=yuv420p")
    for i, shot in enumerate(shots, 1):
        raise_if_cancelled(cancelled)
        path = scratch / f"cut-{i}.mp4"
        run(f"剪辑新闻画面 {i}/{len(shots)}", 36 + int(39 * i / len(shots)),
            "-ss", f"{shot['offset']:.8f}", "-i", shot["file"], "-map", "0:V:0", "-an",
            "-vf", scale, "-frames:v", shot["frames"], "-c:v", "libx264", "-preset", "veryfast",
            "-crf", 18, "-map_metadata", -1, path)
        actual = _stream(probe_media(path, settings.ffprobe_path), "video")
        if int(actual.get("nb_frames") or 0) != shot["frames"]:
            raise ValueError(f"第 {i} 个镜头不足计划帧数，请为片段留出余量。")
        parts.extend([f"file {path.name}", f"duration {shot['frames'] / FPS:.9f}"])
    playlist = atomic_write_text(scratch / "cuts.ffconcat", "\n".join(parts) + "\n")
    video = job / "briefing.mp4"
    run("合并画面、旁白和单行字幕", 80, "-f", "concat", "-safe", 1, "-i", playlist, "-i", "narration.wav",
        "-map", "0:v:0", "-map", "1:a:0", "-vf",
        f"setpts=N/({FPS}*TB),fade=t=in:d=0.4,ass=filename=captions.ass",
        "-r", FPS, "-c:v", "libx264", "-preset", "medium", "-crf", 23, "-maxrate", "1400k",
        "-bufsize", "2800k", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
        video, timeout=max(300, plan["seconds"] * 5))
    return video


def _review(video, plan, settings, cancelled, run):
    report = qa_video(video, ffmpeg_path=settings.video_ffmpeg_path, ffprobe_path=settings.ffprobe_path,
                      subtitle_path=video.parent / "captions.srt", cancel_requested=cancelled)
    stream = _stream(report["probe"], "video")
    errors = report["blocking_errors"]
    if ((stream.get("width"), stream.get("height")) != (WIDTH, HEIGHT)
            or Fraction(stream.get("r_frame_rate", "0")) != FPS
            or int(stream.get("nb_frames", 0)) != plan["frames"]):
        errors.append("成片分辨率、帧率或帧数与时间轴不符。")
    audio = _stream(report["probe"], "audio")
    if abs(float(audio.get("duration") or 0) - plan["frames"] / FPS) > 0.1:
        errors.append("音画时长偏差超过 100 毫秒。")
    if report["subtitles"]["max_lines_per_block"] != 1:
        errors.append("字幕不是单行。")
    samples = []
    if not errors:
        cues = plan["captions"]
        indexes = sorted({0, len(cues) // 2, len(cues) - 1})
        for n, i in enumerate(indexes, 1):
            t = (cues[i]["start"] + cues[i]["end"]) / 2
            path = video.parent / f"review-{i+1}.jpg"
            run(f"抽取成片供人工复核 {n}/{len(indexes)}", 96, "-ss", f"{t:.5f}", "-i", video, "-frames:v", 1,
                "-q:v", 2, "-update", 1, path)
            if not path.is_file():
                errors.append("成片抽帧失败。")
                break
            samples.append(dict(time=t, text=cues[i]["text"], file=path.name))
    report["warnings"].extend(plan["warnings"])
    report.update(passed=not errors and not report["warnings"], review_required=True, frames=samples,
                  size_bytes=video.stat().st_size, manual_checks=[
                      "完整观看并确认素材与所述事件相关，替代画面未被当作现场证据。",
                      "逐句听检数字、版本号、发音、停顿和字幕同步。",
                      "检查开头镜头变化、裁切、抖动、字幕可读性和原画自带文字。",
                  ])
    atomic_write_json(video.parent / "qa.json", report)
    return report


def run_briefing(args, settings, cancelled, progress):
    action = args.briefing_action
    progress("核对清单和本地媒体", 2, None)

    @lru_cache(maxsize=None)
    def probe(path, kind):
        raise_if_cancelled(cancelled)
        return _duration(path, kind, settings)

    brief = read_brief(args.manifest, probe)
    root = (settings.video_production_dir / "briefings").resolve()
    if not root.is_relative_to(settings.base_dir):
        raise ValueError("简讯目录必须位于当前工作区。")
    root.mkdir(parents=True, exist_ok=True)
    job = Path(tempfile.mkdtemp(prefix=f"{brief['date']}-", dir=root))
    plan = build_timeline(brief)
    render = action == "render" and not plan["blockers"] and all(item["clips"] for item in brief["items"])
    files = {"plan": job / "plan.json"}
    with tempfile.TemporaryDirectory(prefix="parts-", dir=job) as temp:
        scratch = Path(temp)
        if render:
            run = _ffmpeg(settings, job, cancelled, progress)
            _narrate(brief, job, scratch, settings, cancelled, progress, run)
            files["audio"] = job / "narration.wav"
            plan = build_timeline(brief)
        atomic_write_json(files["plan"], plan, default=str)
        blocked = bool(plan["gaps"] or plan["blockers"])
        result = dict(action=action, title=plan["title"], job_dir=job, files=files, shots=len(plan["shots"]),
                      seconds=plan["seconds"], estimated=plan["estimated"], review_required=True,
                      gaps=plan["gaps"], blockers=plan["blockers"], warnings=plan["warnings"],
                      substitutions=[shot for shot in plan["shots"] if shot["kind"] != "official"],
                      exit_code=2 if blocked else 0)
        if render and not blocked:
            files["srt"] = write_srt(plan["captions"], job / "captions.srt")
            files["ass"] = write_ass(plan["captions"], job / "captions.ass", width=WIDTH, height=HEIGHT,
                                     font_name="Microsoft YaHei" if os.name == "nt" else "Noto Sans CJK SC",
                                     font_size=66, margin_v=36, bold=True, outline=6, single_line=True)
            video = _pictures(plan, job, scratch, settings, cancelled, run)
            progress("检查实际成片与时间轴", 92, None)
            qa = _review(video, plan, settings, cancelled, run)
            files["qa"] = job / "qa.json"
            result.update(warnings=qa["warnings"], blockers=qa["blocking_errors"], size_bytes=qa["size_bytes"])
            if qa["blocking_errors"]:
                result["exit_code"] = 2
            else:
                files["video"] = video
    progress("简讯任务处理结束", 100, None)
    return result
