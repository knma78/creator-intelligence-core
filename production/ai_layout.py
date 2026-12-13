"""Anchor validated AI directions to exact narration and real TTS timing."""
from production.ai_video import validate_ai_draft
from production.capability_layout import _time_map


def apply_ai_layout(layout, draft, *, script, duration, cues=None):
    draft = validate_ai_draft(draft, script=script)
    timestamp, _, _ = _time_map(script, duration, cues)
    spans, offset = [], 0
    for index, scene in enumerate(draft["scenes"]):
        start = offset
        offset += len(scene["narration"]) + (index < len(draft["scenes"]) - 1)
        spans.append((start, offset, scene))
    cuts = sorted({0, len(script), *(item["script_start"] for item in layout), *(item[0] for item in spans)})
    kept = [0]
    for cut in cuts[1:-1]:
        if timestamp(cut) - timestamp(kept[-1]) >= .2 and duration - timestamp(cut) >= .2:
            kept.append(cut)
    kept.append(len(script))
    result = []
    for start, end in zip(kept, kept[1:]):
        direction = next(scene for left, right, scene in spans if left <= start < right)
        decisions = [decision for item in layout if start < item["script_end"] and end > item["script_start"]
                     for decision in item["capability_decisions"]]
        result.append({"script_excerpt": script[start:end], "script_start": start, "script_end": end,
                       "start": round(timestamp(start), 3), "end": round(timestamp(end), 3),
                       "capability_decisions": decisions, "ai_direction": direction})
    return result
