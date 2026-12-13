"""Local single-narrator fiction video assets and resumable long-text audio."""
from __future__ import annotations

import hashlib
import random
import re
import wave
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from infrastructure.atomic_io import atomic_write_json, atomic_write_text
from infrastructure.cancellation import raise_if_cancelled
from infrastructure.resources import ResourceKind, get_resource_manager
from production.captions import parse_vtt, write_vtt


def clean_novel_text(text: str) -> str:
    # Preserve all story wording, dialogue punctuation and paragraph breaks.
    clean = str(text).replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not 20 <= len(clean) <= 20000:
        raise ValueError("小说正文需要 20–20000 个字符，建议每次制作一个章节或片段。")
    return clean


def narration_chunks(text: str, limit: int = 800) -> list[str]:
    if limit < 20:
        raise ValueError("分段长度过短。")
    result, start = [], 0
    while start < len(text):
        end = min(start + limit, len(text))
        if end < len(text):
            marks = [m.end() + start for m in re.finditer(r'[。！？!?；;\n]', text[start:end])]
            candidates = [offset for offset in marks if offset - start >= limit // 2]
            if candidates:
                end = candidates[-1]
        result.append(text[start:end])
        start = end
    return result


def novel_template() -> dict:
    return {"schema_version": "1.0", "template": "novel_narration_v1",
            "derived_from": {"research_directories": 0},
            "defaults": {"voice": "zh-CN-XiaoxiaoNeural", "tts_rate": "+0%"}}


def novel_storyboard(script: str, *, duration: float, title: str, preview: bool,
                     background: Path | None = None) -> dict:
    clean = clean_novel_text(script)
    return {"schema_version": "1.0", "strategy": "novel_narration", "visual_mode": "generated_novel_atmosphere",
            "title": title.strip() or "小说口播", "template": "novel_narration_v1", "preview": preview,
            "duration_source": "estimate" if preview else "tts_audio",
            "output_duration_seconds": round(duration, 3), "scene_count": 1,
            "scenes": [{"scene_id": "novel-listening-001", "output_start_seconds": 0,
                        "output_end_seconds": round(duration, 3), "duration_seconds": round(duration, 3),
                        "script_start": 0, "script_end": len(clean), "script_excerpt": clean,
                        "visual": {"type": "novel_atmosphere", "path": str(background) if background else None,
                                   "source_title": "程序生成的夜色阅读背景", "origin": "project_generated",
                                   "motion": "slow_zoom", "match_confidence": "not_applicable"},
                        "narrative_role": "story", "transition": "none", "camera_motion": "2% push-in", "capability_decisions": []}],
            "decision_inputs": {"agent_required": False, "research_covers_used": False,
                                "subtitle_style": "center_reading", "narrators": 1},
            "warnings": ["单人朗读，不包含角色分声或剧情动画；请使用自己创作或有权使用的正文。"]}


def _font(size: int):
    for name in ["C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf", "DejaVuSans.ttf"]:
        try:
            return ImageFont.truetype(name, size=size)
        except OSError:
            continue
    return ImageFont.load_default()


def make_novel_background(path: Path, *, title: str, width: int, height: int) -> Path:
    """Generate reusable code-native artwork; no downloaded/research images."""
    gradient = Image.linear_gradient("L").resize((width, height))
    image = ImageOps.colorize(gradient, "#101d36", "#060b16").convert("RGB")
    glow = Image.new("RGB", image.size, "#000000")
    draw = ImageDraw.Draw(glow)
    draw.ellipse((int(width*.32), -int(height*.15), int(width*1.2), int(height*.35)), fill="#213f57")
    glow = glow.filter(ImageFilter.GaussianBlur(max(3, width//10)))
    from PIL import ImageChops
    image = ImageChops.screen(image, glow)
    draw = ImageDraw.Draw(image)
    randomizer = random.Random(hashlib.sha256(title.encode()).hexdigest())
    for _ in range(42):
        x, y = randomizer.randrange(width), randomizer.randrange(height)
        if .28*height < y < .72*height:
            continue
        radius = max(1, width//750)
        draw.ellipse((x, y, x+radius, y+radius), fill="#647b91")
    margin = int(width*.09)
    draw.line((margin, int(height*.15), width-margin, int(height*.15)), fill="#345269", width=max(1, width//540))
    draw.text((margin, int(height*.075)), "NOVEL / AUDIO STORY", font=_font(max(12, width//44)), fill="#91b6ca")
    font = _font(max(18, width//23))
    lines, line = [], ""
    for character in (title.strip() or "小说口播")[:100]:
        if draw.textbbox((0, 0), line+character, font=font)[2] > width-margin*2:
            lines.append(line); line = ""
        line += character
    if line:
        lines.append(line)
    for index, line in enumerate(lines[:2]):
        draw.text((margin, int(height*.18) + index*int(width*.065)), line, font=font, fill="#edf1f5")
    # A quiet horizon and small reading mark leave the central subtitle area clear.
    for index in range(4):
        y = int(height*(.82 + index*.018))
        draw.arc((-width//3, y, width*2, y+height//3), 190, 340, fill="#1d354c", width=max(1, width//540))
    draw.text((margin, int(height*.91)), "倾听故事 · 原文朗读", font=_font(max(12, width//39)), fill="#7894ac")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.stem + ".partial.png")
    image.save(temporary, "PNG")
    temporary.replace(path)
    return path


def synthesize_novel(script: str, narration_path: Path, vtt_path: Path, *, voice: str, rate: str,
                     settings, synthesize, cancel_requested=None, progress_callback=None, force_local: bool = False) -> str:
    """Cache each short request, decode to PCM, merge samples, then encode once."""
    from production.script_video import _run_cancellable_process, _valid_tts_cache, _sha256_file
    from production.assets import read_json
    from production.qa import probe_media

    directory = narration_path.parent / "narration_segments"
    directory.mkdir(parents=True, exist_ok=True)
    pieces = narration_chunks(script)
    cues, records, pcm_paths = [], [], []
    offset = 0.0

    def ffmpeg(command, label):
        with get_resource_manager(settings).lease(ResourceKind.CPU_HEAVY, owner="novel-audio", cancel_requested=cancel_requested):
            code, stdout, stderr = _run_cancellable_process(
                command, cancel_requested=cancel_requested, timeout_seconds=180,
                timeout_message=label + "超时。", cancel_message="小说配音已取消。",
                heartbeat_callback=lambda elapsed: progress_callback and progress_callback("小说配音", 24, f"{label}，已用时 {elapsed} 秒。"))
        if code:
            raise RuntimeError(label + "失败：" + (stderr or stdout)[-500:])

    for index, piece in enumerate(pieces):
        raise_if_cancelled(cancel_requested)
        prefix = directory / f"segment-{index+1:03d}"
        text_path, audio, subtitle = prefix.with_suffix(".txt"), prefix.with_suffix(".mp3"), prefix.with_suffix(".vtt")
        metadata_path, pcm = prefix.with_suffix(".json"), prefix.with_suffix(".wav")
        signature = hashlib.sha256(f"{force_local}\0{voice}\0{rate}\0{piece}".encode()).hexdigest()
        atomic_write_text(text_path, piece)
        metadata = read_json(metadata_path)
        if not _valid_tts_cache(metadata, signature=signature, narration_path=audio,
                                vtt_path=subtitle, ffprobe_path=settings.ffprobe_path):
            engine = synthesize(text_path, audio, subtitle, force_local=force_local or bool(records and records[0]["engine"] == "windows-sapi"))
            metadata = {"signature": signature, "engine": engine, "audio_bytes": audio.stat().st_size,
                        "audio_sha256": _sha256_file(audio), "vtt_bytes": subtitle.stat().st_size,
                        "vtt_sha256": _sha256_file(subtitle), "cue_count": len(parse_vtt(subtitle)),
                        "audio_duration_seconds": float(probe_media(audio, settings.ffprobe_path)["format"]["duration"])}
            atomic_write_json(metadata_path, metadata)
        if records and metadata["engine"] != records[0]["engine"]:
            if force_local:
                raise RuntimeError("分段音色不一致，已停止合并。")
            if progress_callback:
                progress_callback("小说旁白回退", 20, "在线配音中断，统一使用本地旁白重新生成，避免同一章节混用音色。")
            return synthesize_novel(script, narration_path, vtt_path, voice=voice, rate=rate,
                                     settings=settings, synthesize=synthesize, cancel_requested=cancel_requested,
                                     progress_callback=progress_callback, force_local=True)
        # Re-decode cached MP3 as well, so a stale partial PCM file is never reused.
        ffmpeg([settings.video_ffmpeg_path, "-hide_banner", "-loglevel", "error", "-y", "-i", str(audio),
                "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", str(pcm)], "分段音频解码")
        with wave.open(str(pcm), "rb") as reader:
            duration = reader.getnframes() / reader.getframerate()
        raw_cues = parse_vtt(subtitle)
        for cue in raw_cues:
            start, end = min(duration, float(cue["start"])), min(duration, float(cue["end"]))
            if end <= start:
                raise RuntimeError("分段字幕超出有效音频，已停止合并。")
            cues.append({"start": round(offset+start, 3), "end": round(offset+end, 3), "text": cue["text"]})
        records.append({"index": index+1, "text": piece, "engine": metadata["engine"], "start": offset,
                        "end": offset+duration, "audio_sha256": metadata["audio_sha256"], "signature": signature})
        pcm_paths.append(pcm)
        offset += duration
        if progress_callback:
            progress_callback("小说分段配音", 18 + round(10*(index+1)/len(pieces)), f"已完成 {index+1}/{len(pieces)} 段，累计旁白 {offset:.1f} 秒；已完成分段可复用。")

    merged = directory / "combined.partial.wav"
    partial = narration_path.with_name("." + narration_path.stem + ".partial.mp3")
    try:
        with wave.open(str(merged), "wb") as writer:
            writer.setnchannels(1); writer.setsampwidth(2); writer.setframerate(24000)
            for pcm in pcm_paths:
                with wave.open(str(pcm), "rb") as reader:
                    while frames := reader.readframes(24000):
                        raise_if_cancelled(cancel_requested)
                        writer.writeframesraw(frames)
        ffmpeg([settings.video_ffmpeg_path, "-hide_banner", "-loglevel", "error", "-y", "-i", str(merged),
                "-codec:a", "libmp3lame", "-b:a", "128k", str(partial)], "小说旁白合并")
        raise_if_cancelled(cancel_requested)
        partial.replace(narration_path)
        write_vtt(cues, vtt_path)
        atomic_write_json(narration_path.parent / "segments.json", {"schema_version": "1.0", "duration": offset,
                          "segments": records, "timing": "tts_cues; SAPI cues estimated when fallback used"})
    finally:
        partial.unlink(missing_ok=True)
        merged.unlink(missing_ok=True)
    return "segmented:" + ",".join(sorted({record["engine"] for record in records}))
