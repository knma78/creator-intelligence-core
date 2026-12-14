"""News briefings: local source declarations and a narration-led 30 fps edit list."""
from __future__ import annotations

import json
import math
import re
import unicodedata
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from production.captions import display_units

FPS = 30
WIDTH, HEIGHT = 1280, 720
VIDEO = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi"}
AUDIO = {".mp3", ".wav", ".aac", ".m4a", ".flac", ".ogg"}
KINDS = ("official", "partner", "related")


def _text(row, key):
    value = row.get(key)
    if not isinstance(value, str) or not value.strip() or any(ord(c) < 32 for c in value):
        raise ValueError(f"简讯 {key} 必须是非空单行文本。")
    return value.strip()


def _source(row, *, footage=False):
    value = _text(row, "source")
    if footage and value == "self":
        return value
    url = urlsplit(value)
    if url.scheme not in ("http", "https") or not url.hostname or url.username is not None or " " in value:
        raise ValueError("请填写不含登录信息的来源网页 URL；自有画面可填 self。")
    return value


def _media(root, row, key, extensions):
    value = _text(row, key)
    relative = Path(value)
    if relative.anchor or ".." in relative.parts or ":" in value or relative.suffix.lower() not in extensions:
        raise ValueError(f"{key} 需要清单目录内的本地媒体相对路径：{value}")
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f"找不到清单目录内的素材：{value}")
    return path


def _rows(row, key, *, optional=False):
    values = row.get(key, [])
    if not isinstance(values, list) or (not optional and not values) or any(not isinstance(v, dict) for v in values):
        raise ValueError(f"{key} 需要对象列表。")
    return values


def _seconds(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError("素材 in/out 必须是非负秒数。")
    return value


def read_brief(path, probe):
    """Read declarations, not instructions. URLs are citations, never network inputs."""
    path = Path(path).expanduser().resolve(strict=True)
    if not path.is_file() or path.suffix.lower() != ".json" or path.stat().st_size > 2_000_000:
        raise ValueError("请指定不超过 2 MB 的本地简讯 JSON。")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("需要 version 为 1 的简讯清单。")
    day = date.fromisoformat(_text(data, "date"))
    edition = data.get("edition", "weekly" if day.weekday() == 0 else "daily")
    if edition not in ("daily", "weekly"):
        raise ValueError("edition 只能是 daily 或 weekly。")
    items, intervals, blockers, seen = [], {}, [], set()
    total = 0
    for i, row in enumerate(_rows(data, "items"), 1):
        topic = _text(row, "topic")
        if topic in seen:
            raise ValueError(f"本期重复选题：{topic}")
        seen.add(topic)
        status = _text(row, "status")
        if status not in ("official", "reported", "forecast"):
            raise ValueError("status 应区分 official（官方）、reported（报道）、forecast（预测）。")
        if row.get("verified") is not True:
            blockers.append(f"第 {i} 条「{topic}」未确认核对来源。")
        sentences, clips = [], []
        for sentence in _rows(row, "sentences"):
            text = _text(sentence, "text")
            spoken = _text(sentence, "spoken") if "spoken" in sentence else text
            if max(len(text), len(spoken)) > 500 or re.search(r"[{}\\]", text) or "<" in spoken:
                raise ValueError("每句限 500 字符，字幕和朗读稿请用纯文本。")
            total += max(len(text), len(spoken))
            if total > 20_000:
                raise ValueError("单期简讯超过 20000 字符，请分期制作。")
            audio = _media(path.parent, sentence, "audio", AUDIO) if "audio" in sentence else None
            seconds = probe(audio, "audio") if audio else max(1.2, display_units(spoken) / 8.4)
            sentences.append(dict(text=text, spoken=spoken, audio=audio, seconds=seconds,
                                  timing="file" if audio else "estimate"))
        for clip in _rows(row, "clips", optional=True):
            kind = _text(clip, "kind")
            if kind not in KINDS:
                raise ValueError("画面 kind 应为 official、partner 或 related。")
            target = clip.get("sentence")
            if target is not None and (type(target) is not int or not 1 <= target <= len(sentences)):
                raise ValueError(f"第 {i} 条素材的 sentence 必须对应本条从 1 开始的句子序号。")
            file = _media(path.parent, clip, "file", VIDEO)
            duration = probe(file, "video")
            start = _seconds(clip.get("in", 0))
            end = _seconds(clip.get("out", duration))
            if end > duration + 0.001 or end - start < 1 / FPS:
                raise ValueError(f"{file.name} 素材区间无效或越界（时长 {duration:.3f} 秒）。")
            used = intervals.setdefault(file, [])
            if any(start < b and end > a for a, b in used):
                raise ValueError(f"{file.name} 同一画面区间重复使用，请指定不重叠的 in/out。")
            used.append((start, end))
            clips.append(dict(file=file, start=start, frames=math.floor((end - start) * FPS + 1e-6),
                              kind=kind, source=_source(clip, footage=True), sentence=target,
                              reason=_text(clip, "reason") if kind != "official" else ""))
        items.append(dict(topic=topic, status=status, source=_source(row), verified=row.get("verified") is True,
                          sentences=sentences, clips=clips))
    return dict(version=1, date=day.isoformat(), edition=edition, items=items, blockers=blockers,
                title="每周简讯" if edition == "weekly" else "每日简讯")


def _units(text):
    return sum(2 if unicodedata.east_asian_width(c) in "WFA" else 1 for c in text)


def caption_lines(text, seconds):
    """Split for mobile reading, after synthesis. Keep versions and percentages intact."""
    tokens = re.findall(r"[A-Za-z0-9]+(?:[.,:/+-][A-Za-z0-9]+)*%?|.", text)
    if any(_units(t) > 32 for t in tokens):
        raise ValueError("字幕单个词过长，无法安全显示在一行，请缩写。")
    lines = []
    remaining = _units(text)
    target = min(32, max(18, round(remaining / max(1, round(seconds / 2.6)))))
    while tokens:
        if remaining <= min(32, target + 6):
            lines.append("".join(tokens).strip())
            break
        choices = []
        width = 0
        for index, token in enumerate(tokens, 1):
            width += _units(token)
            if width > 32:
                break
            penalty = 0 if token[-1] in "，。！？；、：,; " else 5
            if index < len(tokens) and tokens[index][0] in "，。！？；、：,;!?":
                penalty += 16
            if 0 < remaining - width < 8:
                penalty += 12
            choices.append((abs(width - target) + penalty, index, width))
        _, cut, used = min(choices)
        lines.append("".join(tokens[:cut]).strip())
        tokens = tokens[cut:]
        remaining -= used
    return [line for line in lines if line]


def build_timeline(brief):
    """Quantize cumulative boundaries, not each sentence, to avoid long-form drift."""
    shots, captions, narration, sources, gaps, warnings = [], [], [], [], [], []
    recordings = {}
    elapsed, cursor = 0.0, 0
    for i, item in enumerate(brief["items"], 1):
        sources.append({k: item[k] for k in ("topic", "status", "source", "verified")})
        pool = [dict(clip, used=0) for clip in item["clips"]]
        first_shot = len(shots)
        for j, sentence in enumerate(item["sentences"], 1):
            if sentence["audio"]:
                previous = recordings.setdefault(sentence["audio"], (i, j, sentence["spoken"]))
                if previous[2] != sentence["spoken"]:
                    warnings.append(f"第 {i} 条第 {j} 句与第 {previous[0]} 条第 {previous[1]} 句"
                                    "共用录音但朗读稿不同，请核对。")
            elapsed += sentence["seconds"]
            end = math.ceil(elapsed * FPS - 1e-6)
            if end <= cursor:
                raise ValueError(f"第 {i} 条第 {j} 句配音过短。")
            narration.append(dict(sentence, item=i, number=j, start_frame=cursor, end_frame=end))
            lines = caption_lines(sentence["text"], sentence["seconds"])
            weights = [_units(line) for line in lines]
            total, pos = sum(weights), 0
            for line, weight in zip(lines, weights):
                a = (cursor + round((end - cursor) * pos / total)) / FPS
                pos += weight
                b = (cursor + round((end - cursor) * pos / total)) / FPS
                if b <= a:
                    raise ValueError(f"第 {i} 条第 {j} 句字幕与录音长度不符。")
                if b - a < 0.7 or b - a > 5:
                    warnings.append(f"第 {i} 条第 {j} 句字幕停留 {b-a:.1f} 秒，请复核。")
                captions.append(dict(start=round(a, 3), end=round(b, 3), text=line))
            while cursor < end:
                choices = [c for c in pool if c["sentence"] in (None, j) and c["used"] < c["frames"]]
                if not choices:
                    gaps.append(dict(item=i, sentence=j, topic=item["topic"], start_frame=cursor,
                                     missing_seconds=round((end - cursor) / FPS, 3)))
                    cursor = end
                    break
                last = shots[-1]["file"] if shots else None
                clip = min(choices, key=lambda c: (c["sentence"] is None, KINDS.index(c["kind"]),
                                                    c["file"] == last, c["used"]))
                count = min(end - cursor, clip["frames"] - clip["used"])
                if count > 5 * FPS and any(c["kind"] == clip["kind"] and c["file"] != clip["file"]
                                           and c["sentence"] == clip["sentence"] for c in choices):
                    count = min(4 * FPS, count // 2 if count < 7 * FPS else count)
                shots.append(dict(item=i, sentence=j, start_frame=cursor, frames=count, file=clip["file"],
                                  offset=clip["start"] + clip["used"] / FPS, kind=clip["kind"],
                                  source=clip["source"], reason=clip["reason"]))
                cursor += count
                clip["used"] += count
        if cursor and len({s["file"] for s in shots[first_shot:]}) == 1:
            warnings.append(f"第 {i} 条只有一个视频来源，请复核镜头变化和重复情况。")
    return dict(version=1, title=brief["title"], date=brief["date"], edition=brief["edition"],
                width=WIDTH, height=HEIGHT, fps=FPS, frames=cursor, seconds=round(cursor / FPS, 3),
                estimated=any(s["timing"] == "estimate" for s in narration),
                sources=sources, narration=narration, shots=shots, captions=captions,
                warnings=list(dict.fromkeys(warnings)), blockers=brief["blockers"], gaps=gaps)
