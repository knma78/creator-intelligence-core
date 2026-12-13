"""Read-only timing checks for finished AMVs, with or without an edit plan."""
from bisect import bisect_left
from fractions import Fraction
import json
from pathlib import Path
import re

from beat_media import SR, audio, audible, motion, observed_action, onsets, output, proxy, proxy_size


def number(value):
    return None if value in (None, "N/A") else float(value)


def tracks(path):
    fields = ("stream=codec_type,start_time,duration,nb_frames,avg_frame_rate,width,height:"
              "stream_disposition=attached_pic:format=start_time")
    meta = json.loads(output("ffprobe", "-v", "error", "-show_entries", fields, "-of", "json", path))
    picture = next((s for s in meta["streams"] if s["codec_type"] == "video"
                    and not s.get("disposition", {}).get("attached_pic")), {})
    sound = next((s for s in meta["streams"] if s["codec_type"] == "audio"), {})
    return picture, sound, number(meta.get("format", {}).get("start_time")) or 0.


def audio_measurements(path, offset):
    samples = audio(path)
    return audible(samples), [float(t)+offset for t, _ in onsets(samples)], len(samples)/SR


def cut_frame(path, frame, fps, size, lead):
    lo = max(0, frame-4)
    scores = motion(proxy(path, fps, lo/fps+lead, 9/fps, size))
    if len(scores) < 2:
        return None, "short cut window"
    peak = int(scores.argmax())
    if scores[peak] < max(6., 1.6*float(sorted(scores)[len(scores)//2])):
        return None, "ambiguous cut"
    return lo+peak, "observed cut"


def measure_cues(plan, video, attacks, lead):
    fps = plan["fps"]
    size = proxy_size(plan["width"], plan["height"])
    library = Path(plan["clips"]).resolve()
    events = []
    for s in plan["segments"]:
        c = s["cue"]
        if c is None:
            continue
        frame = c["frame"]
        sh = plan["shots"][s["shot"]]
        event = dict(i=s["i"], src=s["src"], action="cut" if c["kind"] == "cut" else sh["action"] or c["label"],
                     kind=c["kind"], target=frame/fps, audio=None, visual=None, error_frames=None)
        events.append(event)
        if c["kind"] == "soft":
            event.update(status="user_review", reason="check how the shot follows the musical phrase")
            continue
        heard = min(attacks, key=lambda t: abs(t-frame/fps), default=None)
        if heard is None or abs(heard-frame/fps) > 1.5/fps:
            event.update(status="missing_audio", reason="no matching attack in exported audio")
            continue
        event["audio"] = heard
        if c["kind"] == "cut":
            seen, reason = cut_frame(video, frame, fps, size, lead)
        else:
            source = (library/s["src"]).resolve()
            if not source.is_relative_to(library) or not source.is_file():
                event.update(status="uncertain", reason="source frames are unavailable for visual matching")
                continue
            predicted = s["left"]+sh["at"]-round(s["src_start"]*fps)
            seen, reason = observed_action(source, sh["at"], video, frame, s["left"], s["right"],
                                           predicted, fps, size, lead)
        if seen is None:
            event.update(status="uncertain", reason=reason)
            continue
        error = seen-heard*fps
        event.update(visual=seen/fps, error_frames=round(error, 3), reason=reason,
                     status="pass" if abs(error) <= 1+1e-8 else "off_beat")
    return events


def measure(plan, video):
    picture, sound, start = tracks(video)
    first = number(picture.get("start_time")) or 0.
    _, attacks, _ = audio_measurements(video, (number(sound.get("start_time")) or 0.)-first)
    return measure_cues(plan, video, attacks, first-start)


def timing_status(events):
    if any(e["status"] in ("off_beat", "missing_audio") for e in events):
        return "timing_failed"
    if events and all(e["status"] == "pass" for e in events):
        return "timing_passed"
    return "ready_for_review"


def cut_candidates(video, start, attacks):
    # copyts preserves presentation timestamps, including variable frame spacing.
    vf = "scale=160:-2,select='gt(scene,0.30)',metadata=mode=print:key=lavfi.scene_score:file=-"
    raw = output("ffmpeg", "-nostdin", "-v", "error", "-xerror", "-copyts", "-i", video, "-map", "0:V:0",
                 "-vf", vf, "-an", "-fps_mode", "vfr", "-f", "null", "-")
    cuts = []
    for value in re.findall(rb"\bpts_time:\s*([^\s]+)", raw):
        moment = round(float(value)-start, 6)
        j = bisect_left(attacks, moment)
        near = min(attacks[max(0, j-1):j+1], key=lambda t: abs(t-moment), default=None)
        if near is not None and abs(near-moment) > 0.25:
            near = None
        cuts.append(dict(time=moment, nearest_attack=near,
                         offset_ms=round((moment-near)*1000, 1) if near is not None else None))
    return cuts


def mood_notes(plan):
    """Compare source labels with the retained musical phrases on the edited timeline."""
    notes = []
    left = 0
    for phrase in plan.get("music_phrases", []):
        right = left+phrase["b"]-phrase["a"]
        expected = phrase.get("mood")
        for s in plan["segments"]:
            start, end = max(left, s["left"]), min(right, s["right"])
            if start >= end:
                continue
            selected = plan["shots"][s["shot"]].get("mood")
            if not expected or not expected.strip() or selected != expected:
                notes.append(dict(i=s["i"], start=start/plan["fps"], end=end/plan["fps"],
                                  expected=expected, selected=selected or None))
        left = right
    return notes


def inspect_export(video, plan=None, *, measured_events=None, include_cuts=True):
    if plan is not None and (plan.get("version") != 1 or not plan.get("segments") or plan.get("fps", 0) <= 0):
        raise ValueError("Use the edit-list.json produced by beat_edit.py for source-action matching")
    picture, sound, start = tracks(video)
    first = number(picture.get("start_time")) or 0.
    offset = (number(sound.get("start_time")) or 0.)-first
    duration = number(picture.get("duration"))
    rate_value = picture.get("avg_frame_rate")
    rate = float(Fraction(rate_value)) if rate_value not in (None, "0/0", "N/A") else None
    frames = picture.get("nb_frames")
    frames = int(frames) if frames not in (None, "N/A") else None
    issues, attacks, cuts, events, moods = [], [], [], [], []
    audio_length = None
    if sound:
        signal, attacks, decoded_length = audio_measurements(video, offset)
        audio_length = number(sound.get("duration")) or decoded_length
        if not signal:
            issues.append("The audio track contains no audible signal.")
    else:
        issues.append("No audio track.")
    if picture and include_cuts:
        cuts = cut_candidates(video, first, attacks)
    elif not picture:
        issues.append("No video track.")
    tolerance = max(1/rate if rate else 0., 0.05)
    if duration is not None and audio_length is not None and abs(duration-offset-audio_length) > tolerance:
        issues.append(f"Picture ends at {duration:.3f}s and audio ends at {offset+audio_length:.3f}s.")
    if plan is not None and picture:
        expected_length = plan["frames"]/plan["fps"]
        if ((frames is not None and frames != plan["frames"]) or
                (duration is not None and abs(duration-expected_length) > 0.5/plan["fps"]) or
                (rate and abs(rate-plan["fps"]) > 0.001)):
            issues.append(f"The export does not match the plan's {plan['frames']} frames at {plan['fps']} fps.")
        else:
            events = (measure_cues(plan, video, attacks, first-start)
                      if measured_events is None else measured_events)
            moods = mood_notes(plan)
    status = "technical_issues" if issues else timing_status(events)
    if moods and status == "timing_passed":
        status = "ready_for_review"
    return dict(status=status, review_owner="user",
                semantic_review="pending", duration=duration, fps=rate, frames=frames, audio_duration=audio_length,
                audio_start=offset if sound else None, attacks=attacks, cuts=cuts, events=events, mood_notes=moods,
                issues=issues)
