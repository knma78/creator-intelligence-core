"""Benchmark-arc template: load it, map its phases onto an edited timeline,
and score an export against it.

The template (templates/benchmark-arc.json) records measured structure of the
reference video BV1KNTs6aENW: a five-phase density arc, an onset-grid
alignment target, a ~40% face close-up reference share, breath frames, soft
transitions in the slow phase, and energy pairing by measured RMS. All times
in the template are fractions of total duration, so it applies to any song;
only the BPM, motifs and source clips change per video.

Where the template is conditional, this module uses the MEASURED values as
defaults (breath frame every ~20 s, smile close-up ending, face ~40%) and
lets the guide override them; every override is recorded in the summary so
the choice is visible instead of silent.
"""
import json
import math
from pathlib import Path

import numpy as np

# Measured defaults from the benchmark (see BENCHMARK-BV1KNTs6aENW-NOTES.md).
DEFAULT_BREATH_INTERVAL_S = 20.0
DEFAULT_BREATH_S = (2.0, 3.0)
DEFAULT_FACE_SHARE = 0.4
DEFAULT_FINAL_HOLD_S = 1.83

# A phase shorter than this is not a phase; merge it into its neighbour.
MIN_PHASE_S = {"brake": 2.0}
MIN_PHASE_DEFAULT_S = 0.8


class TemplateError(ValueError):
    """One-line, user-readable template problem (no traceback needed)."""


def load_template(path):
    """Read and validate a benchmark-arc template JSON file."""
    path = Path(path)
    if not path.is_file():
        raise TemplateError(f"Template not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise TemplateError(f"Template is not valid JSON: {path} ({exc})") from None
    if not isinstance(data, dict):
        raise TemplateError(f"Template must be a JSON object: {path}")
    if data.get("template") != "benchmark-arc":
        raise TemplateError(f"Template is not a benchmark-arc template: {path}")
    arc = data.get("arc")
    if not isinstance(arc, list) or not arc:
        raise TemplateError(f"Template is missing a non-empty 'arc' list: {path}")
    for i, phase in enumerate(arc):
        if not isinstance(phase, dict) or "phase" not in phase or "span" not in phase:
            raise TemplateError(f"Template arc phase {i} needs 'phase' and 'span': {path}")
        span = phase["span"]
        if (not isinstance(span, (list, tuple)) or len(span) != 2
                or not all(isinstance(v, (int, float)) for v in span)
                or not 0.0 <= span[0] < span[1] <= 1.0):
            raise TemplateError(f"Template arc phase {i} has an invalid 'span': {path}")
    if arc[0]["span"][0] != 0.0 or arc[-1]["span"][1] != 1.0:
        raise TemplateError(f"Template arc must cover 0.0 to 1.0: {path}")
    return data


def _parse_range(text):
    """Parse 'a-b' seconds (e.g. '0.5-1.0') into (min, max); None if unparsable."""
    if not isinstance(text, str):
        return None
    try:
        lo, hi = text.replace("约", "").split("-", 1)
        return float(lo), float(hi)
    except ValueError:
        return None


def _parse_rate(text):
    """Parse a cuts-per-second string ('1.5-2.0', '约0.5') into (min, max)."""
    if not isinstance(text, str):
        return None
    try:
        cleaned = text.replace("约", "")
        if "-" in cleaned:
            lo, hi = cleaned.split("-", 1)
            return float(lo), float(hi)
        value = float(cleaned)
        return value, value
    except ValueError:
        return None


def arc_phases(template, total_frames, fps):
    """Map the template arc onto an edited timeline of total_frames.

    Returns a list of dicts with frame boundaries and shot-length targets.
    Phases too short to be a phase are merged into a neighbour (recorded in
    the returned 'merged' list); phases are never invented. The final phase
    is kept whenever it still holds at least one frame.
    """
    total_s = total_frames / fps
    phases = []
    for raw in template["arc"]:
        start = int(round(raw["span"][0] * total_frames))
        end = int(round(raw["span"][1] * total_frames))
        shot = _parse_range(raw.get("shot_s"))
        phases.append(dict(phase=raw["phase"], start=start, end=end,
                           shot_min_s=shot[0] if shot else None,
                           shot_max_s=shot[1] if shot else None,
                           cuts=_parse_rate(raw.get("cuts_per_s")),
                           final_hold_s=(float(raw["final_hold_s"])
                                         if raw.get("final_hold_s") is not None else None),
                           role=raw.get("role", "")))
    merged = []
    kept = []
    for phase in phases:
        span_s = (phase["end"] - phase["start"]) / fps
        minimum = MIN_PHASE_S.get("brake", MIN_PHASE_DEFAULT_S) if phase["phase"] in ("刹车/呼吸段", "brake") \
            else MIN_PHASE_DEFAULT_S
        if span_s < minimum and phase["end"] - phase["start"] > 0:
            if kept:
                kept[-1]["end"] = phase["end"]
                kept[-1]["role"] += f" (merged {phase['phase']})"
                merged.append(phase["phase"])
                continue
            if len(phases) > 1:
                phases[1]["start"] = phase["start"]
                merged.append(phase["phase"])
                continue
        kept.append(phase)
    # Guarantee full coverage with no gaps from rounding.
    for prev, cur in zip(kept, kept[1:]):
        cur["start"] = prev["end"]
    if kept:
        kept[0]["start"] = 0
        kept[-1]["end"] = total_frames
    return kept, merged


def phase_at(phases, frame):
    """Return the phase dict covering output frame `frame`."""
    for phase in phases:
        if phase["start"] <= frame < phase["end"]:
            return phase
    return phases[-1]


def energy_profile(samples, sr=24000, window_s=0.1):
    """Per-window RMS energy of the (edited) soundtrack, as plain floats."""
    block = max(1, int(sr * window_s))
    usable = len(samples) // block * block
    if usable == 0:
        return [], []
    chunks = np.asarray(samples[:usable], dtype=float).reshape(-1, block)
    rms = np.sqrt(np.mean(chunks ** 2, axis=1))
    times = [round(i * window_s, 3) for i in range(len(rms))]
    return times, [float(v) for v in rms]


def quietest_window(times, rms, width_s=2.0):
    """Start second and mean RMS of the quietest `width_s` window."""
    if not rms:
        return None, None
    step = max(1, int(round(width_s / 0.1)))
    best_i, best_mean = 0, None
    for i in range(0, max(1, len(rms) - step + 1)):
        mean = sum(rms[i:i + step]) / len(rms[i:i + step])
        if best_mean is None or mean < best_mean:
            best_i, best_mean = i, mean
    return times[best_i], float(best_mean)


def loudest_point(times, rms):
    """Time second and RMS of the loudest 0.1 s window."""
    if not rms:
        return None, None
    i = max(range(len(rms)), key=lambda j: rms[j])
    return times[i], float(rms[i])


def face_share(segments, shots):
    """Share of segments whose shot is tagged face_closeup; None if untagged."""
    tagged = [s for s in segments if shots[s["shot"]].get("face_closeup")]
    if not any(shots[s["shot"]].get("face_closeup") for s in segments):
        return None, 0, len(segments)
    return round(len(tagged) / len(segments), 3) if segments else None, len(tagged), len(segments)


def template_summary(template, phases, merged, segments, shots, total_frames, fps,
                     energy=None, overrides=None):
    """Score a finished plan against the template. All values are JSON-safe."""
    total_s = total_frames / fps
    share, face_n, total_n = face_share(segments, shots)
    target_share = float(template.get("shot_mix", {}).get("reference_face_closeup_share",
                                                         DEFAULT_FACE_SHARE))
    breaths = [s for s in segments if shots[s["shot"]].get("breath")]
    last = segments[-1] if segments else None
    last_shot = shots[last["shot"]] if last else {}
    ending_ok = bool(last_shot.get("ending") or last_shot.get("face_closeup")) if last else False
    # Per-phase density: shot starts per phase, opening frame omitted.
    density = []
    for phase in phases:
        starts = sum(1 for s in segments if s["left"] > 0
                     and phase["start"] <= s["left"] < phase["end"])
        span_s = (phase["end"] - phase["start"]) / fps
        density.append(dict(phase=phase["phase"], shots=starts,
                            cuts_per_s=round(starts / span_s, 2) if span_s else None))
    summary = dict(template=template.get("template"),
                   name=template.get("name", ""),
                   # 2026-12-05: explicit status, never silent. A plan that
                   # fell back to untemplated placement is DEGRADED, not a
                   # templated cut; callers must not present it as one.
                   status=("DEGRADED" if overrides else "OK"),
                   total_s=round(total_s, 3), fps=fps,
                   phases=[dict(phase=p["phase"], start_s=round(p["start"] / fps, 3),
                                end_s=round(p["end"] / fps, 3)) for p in phases],
                   merged_phases=merged,
                   face_share=share, face_shots=face_n, total_shots=total_n,
                   face_target=target_share,
                   face_note=("no face_closeup tags in guide; share not measured"
                              if share is None else ""),
                   breath_shots=len(breaths),
                   breath_seconds=[round((s["right"] - s["left"]) / fps, 3) for s in breaths],
                   ending_ok=ending_ok,
                   ending_shot=("ending" if last_shot.get("ending") else
                                "face_closeup" if last_shot.get("face_closeup") else "other")
                   if last else None,
                   density=density,
                   overrides=overrides or [])
    if energy is not None:
        times, rms = energy
        quiet_t, quiet_rms = quietest_window(times, rms)
        loud_t, loud_rms = loudest_point(times, rms)
        brake = next((p for p in phases if p["phase"] in ("刹车/呼吸段", "brake")), None)
        summary["energy"] = dict(
            quietest_window_s=quiet_t, quietest_rms=round(quiet_rms, 4) if quiet_rms is not None else None,
            loudest_s=loud_t, loudest_rms=round(loud_rms, 4) if loud_rms is not None else None,
            brake_covers_quiet=(brake is not None and quiet_t is not None
                                and brake["start"] / fps <= quiet_t < brake["end"] / fps),
            loudest_segment=(next((s["i"] for s in segments
                                  if s["left"] / fps <= (loud_t or 0) < s["right"] / fps), None)
                             if loud_t is not None else None))
    return summary
