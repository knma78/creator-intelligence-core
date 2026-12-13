#!/usr/bin/env python3
"""Plan, render and verify action-to-music edits for Muse."""
import argparse
import math
import os
from pathlib import Path
import shutil
import sqlite3
import sys

try:
    from assemble import main as assemble_candidate
    from beat_check import inspect_export, measure
    from beat_io import digest, job_dir, read, save
    from beat_media import SR, audio, audible, edited_music, onsets, output, phrase_suggestions, proxy_size, scan_shots
    from beat_plan import catalog, music_options, place, remap, source_start
    from beat_score import finish_score, start_score
    from review_policy import record_audience
    from template_arc import (DEFAULT_FACE_SHARE, arc_phases, energy_profile,
                              load_template, loudest_point, quietest_window,
                              template_summary)
except ModuleNotFoundError as error:
    if error.name == "numpy":
        raise SystemExit("Beat editing requires NumPy in this Python environment.") from None
    raise

SCRIPTS = Path(__file__).resolve().parent
VIDEO = {".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".mts", ".m2ts"}


def inputs(args):
    clips = args.clips.resolve()
    if not clips.is_dir() or not args.music.is_file():
        raise ValueError("Supply a clip directory and a local soundtrack")
    if args.width < 2 or args.height < 2 or args.width % 2 or args.height % 2 or args.fps < 1:
        raise ValueError("Use positive even dimensions and a positive integer frame rate")
    guide = read(args.guide) if getattr(args, "guide", None) else {}
    samples = audio(args.music)
    if not audible(samples):
        raise ValueError("Soundtrack contains no audible signal")
    size = proxy_size(args.width, args.height)
    if "shots" not in guide:
        shots = []
        for directory, children, names in os.walk(clips):
            base = Path(directory)
            children[:] = sorted(d for d in children if not (base/d/".amv-beat-run").is_file())
            for name in sorted(names):
                path = base/name
                if path.suffix.lower() in VIDEO and path.is_file():
                    shots.extend(scan_shots(path, path.relative_to(clips).as_posix(), args.fps, size))
        guide["shots"] = shots
    if "phrases" not in guide:
        guide["phrases"] = phrase_suggestions(samples, args.fps)
    guide.setdefault("cues", [])
    return clips, guide, samples, onsets(samples)


def place_with_fallback(shots, length, required, moods, attacks, fps, arc_kwargs, state):
    """Place with template steering; fall back to plain placement when the
    footage cannot support the template density, and record the fallback.

    2026-12-05: the fallback is no longer silent. It prints a WARNING and
    the plan's template summary carries status DEGRADED (see
    template_summary). A degraded plan is still rendered so the run does
    not die on short footage, but it must not be presented or delivered
    as a templated cut -- check plan["template"]["status"] first.
    """
    try:
        return place(shots, length, required, moods, attacks, fps, **arc_kwargs)
    except ValueError as exc:
        if not arc_kwargs:
            raise
        if not state.get("arc_fell_back"):
            print(f"WARNING: template placement infeasible ({exc}); "
                  "used untemplated placement; template status is DEGRADED, "
                  "not a templated cut.", file=sys.stderr)
        state["arc_fell_back"] = True
        return place(shots, length, required, moods, attacks, fps)


def prepare(args, job):
    clips, guide, samples, attacks = inputs(args)
    fps = args.fps
    shots = catalog(guide["shots"], clips, fps)
    template = None
    if getattr(args, "template", None):
        template = load_template(args.template)
    if args.command == "scan":
        guide["suggested_attacks"] = [{"time": t, "strength": round(s, 3)} for t, s in attacks]
        if template is not None:
            guide["template"] = {"name": template.get("name", ""), "path": str(args.template)}
            times, rms = energy_profile(samples)
            quiet_t, quiet_rms = quietest_window(times, rms)
            loud_t, loud_rms = loudest_point(times, rms)
            guide["template_energy"] = {"quietest_window_s": quiet_t, "quietest_rms": quiet_rms,
                                        "loudest_s": loud_t, "loudest_rms": loud_rms}
        save(job/"guide.json", guide)
        print(f"{len(shots)} source windows and {len(attacks)} audio attacks")
        return None
    options = music_options(guide["phrases"], guide["cues"], sum(s["hi"]-s["lo"] for s in shots),
                            math.ceil(len(samples)*fps/SR-1e-6), fps, shots=shots)
    mix = job/"song-edit.wav"
    reason = ""
    for parts in options:
        length, required, moods = remap(parts, guide["cues"], fps)
        predicted, cursor = [], 0
        for part in parts:
            predicted.extend(((cursor+t*fps-part["a"])/fps, s) for t, s in attacks
                             if part["a"] <= t*fps < part["b"])
            cursor += part["b"]-part["a"]
        arc, merged, arc_kwargs = None, [], {}
        fell_back = {"arc_fell_back": False}
        if template is not None:
            arc, merged = arc_phases(template, length, fps)
            final_hold = next((p["final_hold_s"] for p in arc if p.get("final_hold_s")), None)
            arc_kwargs = dict(
                arc=arc,
                final_hold_frames=(round(final_hold*fps) if final_hold else None),
                face_target=float(template.get("shot_mix", {}).get("reference_face_closeup_share",
                                                                  DEFAULT_FACE_SHARE)))
        try:
            place_with_fallback(shots, length, required, moods, predicted, fps, arc_kwargs, fell_back)
            edited_music(args.music, [(p["a"], p["b"]) for p in parts], fps, mix)
            final_audio = audio(mix)
            if abs(len(final_audio)/SR-length/fps) > 0.5/fps:
                raise ValueError("Prepared soundtrack does not cover the planned phrase lengths")
            if template is not None:
                energy = energy_profile(final_audio)
                quiet_t, _ = quietest_window(energy[0], energy[1])
                loud_t, _ = loudest_point(energy[0], energy[1])
                arc_kwargs["loudest_frame"] = round(loud_t*fps) if loud_t is not None else None
                arc_kwargs["quiet_frame"] = round(quiet_t*fps) if quiet_t is not None else None
            segments = place_with_fallback(shots, length, required, moods, onsets(final_audio),
                                           fps, arc_kwargs, fell_back)
            if not any(s["cue"] for s in segments):
                raise ValueError("No verifiable musical or visual anchor in this selection")
        except ValueError as error:
            reason = str(error)
            continue
        plan = dict(version=1, fps=fps, width=args.width, height=args.height, frames=length,
                    clips=str(clips), music_sha256=digest(mix), music_phrases=parts,
                    guided=bool(args.guide),
                    zoom=getattr(args, "zoom", "static"),
                    stabilize=bool(getattr(args, "stabilize", False)),
                    shots=shots, segments=segments)
        if template is not None:
            overrides = (["arc placement infeasible with the available shots; "
                          "used untemplated placement"] if fell_back["arc_fell_back"] else [])
            plan["template"] = template_summary(
                template, arc, merged, segments, shots, length, fps,
                energy=energy_profile(final_audio), overrides=overrides)
        save(job/"edit-list.json", plan)
        return plan
    raise ValueError(reason or "No supported phrase selection")


def repair(plan, failures, tried):
    fps = plan["fps"]
    changed = set()
    used = {s["shot"] for s in plan["segments"]}
    for event in failures:
        s = plan["segments"][event["i"]]
        c = s["cue"]
        cur = s["shot"]
        sh = plan["shots"][cur]
        start = round(s["src_start"]*fps)
        length = s["right"]-s["left"]
        tried.add((s["i"], cur, start))
        if event["status"] == "missing_audio":
            continue
        if event["status"] == "off_beat" and c["kind"] != "cut":
            shifted = start+round(event["error_frames"])
            if (sh["lo"] <= shifted <= sh["hi"]-length and shifted <= sh["at"] < shifted+length
                    and (s["i"], cur, shifted) not in tried):
                s["src_start"] = shifted/fps
                changed.add(s["i"])
                continue
        alternatives = []
        for j, candidate in enumerate(plan["shots"]):
            if j in used or (s["mood"] and s["mood"] != candidate["mood"]):
                continue
            if c["action"] and c["action"] != candidate["action"]:
                continue
            frame = round(event["audio"]*fps) if event.get("audio") is not None else c["frame"]
            pos = (candidate["lo"] if c["kind"] == "cut" else
                   source_start(candidate, s["left"], s["right"], frame))
            if pos is not None and pos+length <= candidate["hi"] and (s["i"], j, pos) not in tried:
                alternatives.append((abs(sh["energy"]-candidate["energy"]), j, pos))
        if alternatives:
            if plan.get("template") and s["right"] == plan["frames"]:
                # A repair must not break the template ending: prefer an
                # ending-tagged replacement, else a face close-up, else any.
                ending = [a for a in alternatives if plan["shots"][a[1]].get("ending")]
                face = [a for a in alternatives if plan["shots"][a[1]].get("face_closeup")]
                alternatives = ending or face or alternatives
            _, j, start = min(alternatives)
            used.remove(cur)
            used.add(j)
            s.update(shot=j, src=plan["shots"][j]["src"], src_start=start/fps)
            changed.add(s["i"])
    return changed


def verify_plan(plan, mix):
    if plan.get("version") != 1 or digest(mix) != plan.get("music_sha256"):
        raise ValueError("Plan version or prepared audio does not match")
    fps, cursor, used = plan["fps"], 0, set()
    if type(fps) is not int or fps < 1 or any(type(plan[k]) is not int or plan[k] < 2 or plan[k] % 2
                                              for k in ("width", "height")):
        raise ValueError("Invalid edit dimensions or frame rate")
    clips = Path(plan["clips"]).resolve()
    for sh in plan["shots"]:
        source = (clips/sh["src"]).resolve()
        if (not source.is_relative_to(clips) or not source.is_file() or not 0 <= sh["lo"] < sh["hi"]
                or sh["at"] is not None and not sh["lo"] <= sh["at"] < sh["hi"]):
            raise ValueError("Invalid source or action in the shot catalogue")
    for i, s in enumerate(plan["segments"]):
        j = s["shot"]
        if not 0 <= j < len(plan["shots"]) or j in used:
            raise ValueError("Invalid or reused shot")
        used.add(j)
        sh = plan["shots"][j]
        start = round(s["src_start"]*fps)
        n = s["right"]-s["left"]
        if (s["i"] != i or s["left"] != cursor or n <= 0 or round(s["dur"]*fps) != n
                or s["src"] != sh["src"]
                or not sh["lo"] <= start <= sh["hi"]-n):
            raise ValueError(f"Inconsistent edit or source handles at segment {i}")
        c = s["cue"]
        if c is not None and (c["kind"] not in ("hard", "cut", "soft")
                              or not cursor <= c["frame"] < s["right"]
                              or c["kind"] != "cut" and sh["at"] is None):
            raise ValueError(f"Invalid cue at segment {i}")
        cursor = s["right"]
    if cursor != plan["frames"] or not any(s["cue"] for s in plan["segments"]):
        raise ValueError("Edit must cover the soundtrack and contain reviewable cues")


def print_review_points(events):
    for event in events:
        if event["status"] == "pass":
            continue
        detail = event["reason"]
        if event["status"] == "off_beat":
            detail = f"{event['error_frames']:+.2f} frames (positive means the picture is late)"
        print(f"  {event['target']:.3f}s | {event['action'] or event['kind']} | {detail}")


def deliver_export(job, report):
    events = report["passes"][-1]["events"]
    video = job/"rough.mp4"
    plan = read(job/"edit-list.json")
    fingerprint = digest(video)
    inspection = inspect_export(video, plan, measured_events=events, include_cuts=False)
    status = inspection["status"]
    report.update(issues=inspection["issues"], mood_notes=inspection["mood_notes"])
    grading = start_score(video, job, plan, inspection=inspection, expected_sha=fingerprint)
    report.update(status=status, file=video.name, sha256=grading["video_sha256"], plan_sha256=digest(job/"edit-list.json"),
                  review_owner="user", semantic_review="pending", score_status=grading["status"],
                  score_report="score-report.json", next_action=grading["next_action"])
    save(job/"sync-report.json", report)
    print(f"{status} | {grading['status']} | {job/'score-report.json'}", flush=True)
    print_review_points(events)
    return 2 if status == "timing_failed" or grading["status"] == "rework_required" else 0


def check(args, job):
    plan = read(args.plan) if args.plan else None
    if args.clips:
        if plan is None:
            raise ValueError("--clips accompanies --plan when the source library has moved")
        plan["clips"] = str(args.clips.resolve())
    fingerprint = digest(args.video)
    report = inspect_export(args.video, plan)
    score_plan = dict(plan or {})
    if args.score_map:
        score_plan["score_map"] = read(args.score_map)
    if "No video track." not in report["issues"]:
        grading = start_score(args.video, job, score_plan, inspection=report, expected_sha=fingerprint)
        report.update(score_status=grading["status"], score_report="score-report.json",
                      next_action=grading["next_action"])
    report.update(video=str(args.video.resolve()), sha256=fingerprint)
    if args.plan:
        report["plan_sha256"] = digest(args.plan)
    dest = job/"check-report.json"
    save(dest, report)
    print(f"{report['status']}: {dest}")
    print(f"{len(report['cuts'])} cut candidates, {len(report['attacks'])} audio attacks, "
          f"{len(report['events'])} planned cues.")
    for issue in report["issues"]:
        print(issue)
    if plan is None:
        for cut in report["cuts"][:12]:
            offset = cut["offset_ms"]
            note = "no attack within 250 ms" if offset is None else f"{offset:+.1f} ms from nearest attack"
            print(f"  {cut['time']:.3f}s | cut candidate | {note}")
    print_review_points(report["events"])
    for note in report["mood_notes"]:
        interval = f"{note['start']:.3f}–{note['end']:.3f}s"
        print(f"  {interval} | music: {note['expected']} | shot: {note['selected'] or '(unlabelled)'}")
    return 2 if (report["status"] in ("timing_failed", "technical_issues")
                 or report.get("score_status") == "rework_required") else 0


def render(job, plan, review_round=0):
    mix = job/"song-edit.wav"
    verify_plan(plan, mix)
    tried, passes = set(), []
    changed = {s["i"] for s in plan["segments"]}
    video = job/"rough.mp4"
    for attempt in range(3):
        save(job/"edit-list.json", plan)
        render_input = job/"render-list.json"
        save(render_input, {"segments": [s for s in plan["segments"] if s["i"] in changed]})
        output(sys.executable, SCRIPTS/"render_segments.py", render_input, "--clips", plan["clips"],
               "--out", job/"segs", "--width", plan["width"], "--height", plan["height"], "--fps", plan["fps"],
               "--zoom", plan.get("zoom", "static"),
               * (["--stabilize"] if plan.get("stabilize") else []))
        try:
            assemble_candidate([str(job/"edit-list.json"), "--segs", str(job/"segs"),
                                "--music", str(mix), "-o", str(video)], queue_score=False)
        except SystemExit as error:
            raise ValueError(f"Could not assemble candidate: {error}") from error
        events = measure(plan, video)
        passes.append(dict(attempt=attempt+1, rendered=sorted(changed), events=events))
        failed = [e for e in events if e["status"] not in ("pass", "user_review")]
        if not failed or attempt == 2:
            break
        changed = repair(plan, failed, tried)
        if not changed:
            break
    report = dict(frames=plan["frames"], fps=plan["fps"], review_round=review_round, passes=passes)
    if plan.get("template"):
        report["template"] = plan["template"]
    return deliver_export(job, report)


def copy_plan(path, job):
    plan = read(path)
    source_mix = path.parent/"song-edit.wav"
    verify_plan(plan, source_mix)
    shutil.copyfile(source_mix, job/"song-edit.wav")
    shutil.copyfile(path, job/"edit-list.json")
    return plan


def review(args, job):
    original = args.report.parent
    report, obs = read(args.report), read(args.observations)
    artifact = original/report["file"]
    if (artifact.parent.resolve() != original.resolve() or digest(artifact) != report["sha256"]
            or digest(original/"edit-list.json") != report["plan_sha256"]
            or obs.get("video_sha256") != report["sha256"]):
        raise ValueError("Observations must match the exact exported video and edit list")
    plan = copy_plan(original/"edit-list.json", job)
    fps = plan["fps"]
    machine = {e["i"]: e for e in report["passes"][-1]["events"]}
    rows = obs.get("events", [])
    if sorted(r["i"] for r in rows) != sorted(machine) or type(obs.get("sequence_ok")) is not bool:
        raise ValueError("Review every reported cue exactly once and state whether the sequence fits")
    failures = []
    for r in rows:
        s = plan["segments"][r["i"]]
        c = s["cue"]
        heard, seen = r.get("heard"), r.get("seen")
        if (type(r.get("fits")) is not bool or not isinstance(heard, (int, float))
                or not math.isfinite(heard) or abs(heard*fps-c["frame"]) > max(3, fps*0.25)):
            raise ValueError("Each review needs a real music time near its cue and a fits verdict")
        err = None
        if seen is not None:
            if not math.isfinite(seen) or not s["left"] <= round(seen*fps) < s["right"]:
                raise ValueError("Observed action time falls outside its shot")
            err = (seen-heard)*fps
        if r["fits"] and err is None:
            raise ValueError("A confirmed action needs its observed time")
        status = "wrong_action" if not r["fits"] else ("off_beat" if c["kind"] != "soft" and abs(err) > 1+1e-8 else "pass")
        measured = machine[r["i"]]
        if status == "pass" and measured["status"] in ("off_beat", "missing_audio"):
            raise ValueError("Observed verdict conflicts with a measured timing failure; recheck the export")
        if status != "pass":
            failures.append(dict(i=r["i"], status=status, audio=heard, error_frames=err))
    save(job/"review-observations.json", obs)
    if not failures and obs["sequence_ok"]:
        shutil.copyfile(artifact, job/"rough.mp4")
        return deliver_export(job, report)
    if not failures or report["review_round"] >= 2 or not repair(plan, failures, set()):
        save(job/"sync-report.json", {"status": "needs_new_selection", "source_report": str(args.report.resolve()),
                                      "events": failures})
        print("Muse must revise the shot or phrase selection", file=sys.stderr)
        return 2
    return render(job, plan, report["review_round"]+1)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)
    for name in ("scan", "run", "render", "check", "review", "score", "audience"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--out", type=Path, default=Path("beat-runs"), help="Parent of a fresh run directory")
        if name in ("scan", "run"):
            cmd.add_argument("--clips", type=Path, required=True)
            cmd.add_argument("--music", type=Path, required=True)
            cmd.add_argument("--fps", type=int, default=24)
            cmd.add_argument("--width", type=int, default=1920)
            cmd.add_argument("--height", type=int, default=1080)
            cmd.add_argument("--template", type=Path,
                             help="Benchmark-arc template JSON (templates/benchmark-arc.json)")
            if name == "run":
                cmd.add_argument("--guide", type=Path, help="Source actions and music phrases reviewed by Muse")
                cmd.add_argument("--zoom", choices=("static", "zoom"), default="static",
                                 help="static: no push-in (default, no zoompan shake); "
                                      "zoom: old alternating 1.00<->1.04 zoompan")
                cmd.add_argument("--stabilize", action="store_true",
                                 help="vidstab two-pass per segment (for genuinely shaky sources)")
        elif name == "render":
            cmd.add_argument("--plan", type=Path, required=True)
        elif name == "check":
            cmd.add_argument("--video", type=Path, required=True, help="Finished video to inspect without rendering")
            cmd.add_argument("--plan", type=Path, help="Optional action-to-music edit-list.json")
            cmd.add_argument("--clips", type=Path, help="Location of the source clips if the library moved")
            cmd.add_argument("--score-map", type=Path, help="Music-only phrases and cues on the finished timeline")
        elif name == "audience":
            cmd.add_argument("--report", type=Path, required=True)
            cmd.add_argument("--points", type=int, required=True)
            cmd.add_argument("--reason", required=True, help="User-supplied basis from published audience feedback")
        elif name == "score":
            cmd.add_argument("--targets", type=Path, required=True, help="score-targets.json from this export")
            cmd.add_argument("--evidence", type=Path, required=True, help="Muse's completed score-evidence.json")
        else:
            cmd.add_argument("--report", type=Path, required=True)
            cmd.add_argument("--observations", type=Path, required=True)
    args = ap.parse_args()
    job = job_dir(args.out)
    try:
        if args.command == "audience":
            return record_audience(args.report, args.points, args.reason, job)
        if args.command == "score":
            return finish_score(args.targets, args.evidence, job)
        if args.command == "check":
            return check(args, job)
        if args.command == "review":
            return review(args, job)
        plan = copy_plan(args.plan, job) if args.command == "render" else prepare(args, job)
        return render(job, plan) if plan else 0
    except (ValueError, OSError, KeyError, IndexError, TypeError, sqlite3.Error) as exc:
        save(job/"failure.json", {"status": "failed", "reason": str(exc)})
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
