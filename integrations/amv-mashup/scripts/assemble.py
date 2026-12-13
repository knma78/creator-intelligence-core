#!/usr/bin/env python3
"""Assemble a music-video edit using the selected rendered picture as the clock.

Usage:
    python assemble.py edit-list.json --segs ./segs --print-duration
    python assemble.py edit-list.json --segs ./segs --music song-edit.m4a -o rough.mp4

An explicit --duration selects a fixed runtime. Add --no-pad to prohibit a
final frame hold and silence in that mode. The picture-led default never pads.
No ending fade is applied by default (T3: the ending must not fade to black
unless explicitly chosen); pass --fade-out SECONDS to opt into one.
"""
import argparse, json, math, os, subprocess, sys, tempfile
from fractions import Fraction
from pathlib import Path


def run(cmd, label):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print(f"FAIL {label}\n{r.stderr[-2000:]}", file=sys.stderr)
        raise SystemExit(1)
    return r


def picture_duration(path):
    result = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                  "stream=nb_frames,avg_frame_rate,r_frame_rate,duration_ts,time_base",
                  "-of", "json", path], f"measure {path}")
    video = next(iter(json.loads(result.stdout)["streams"]), {})
    # The renderer produces CFR shots. The MP4 edit list can round the last
    # frame's duration by a fraction of a millisecond on every shot.
    frame_seconds = None
    try:
        count = int(video["nb_frames"])
        rate = Fraction(video["avg_frame_rate"])
        if count > 0 and rate > 0:
            frame_seconds = count / rate
            if Fraction(video["r_frame_rate"]) == rate:
                return frame_seconds
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        pass
    try:
        seconds = int(video["duration_ts"]) * Fraction(video["time_base"])
        if seconds > 0:
            return seconds
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        pass
    if frame_seconds is not None:
        return frame_seconds
    raise SystemExit(f"Cannot measure the video stream in {path}. Re-render this segment.")


def main(argv=None, *, queue_score=True):
    ap = argparse.ArgumentParser()
    ap.add_argument("edit_list")
    ap.add_argument("--segs", default="./segs")
    ap.add_argument("--music", help="Prepared soundtrack, required for export.")
    ap.add_argument("-o", "--output")
    ap.add_argument("--print-duration", action="store_true",
                    help="Print selected picture duration in seconds without encoding.")
    ap.add_argument("--duration", type=float,
                    help="Override the measured picture duration with an explicit target in seconds.")
    ap.add_argument("--no-pad", action="store_true",
                    help="Require picture and music coverage. This is automatic for a picture-led export.")
    ap.add_argument("--fade-out", type=float, default=0.0,
                    help="Optional ending fade-out in seconds (default 0: no fade). "
                         "Only pass this when the ending fade is explicitly chosen.")
    args = ap.parse_args(argv)
    from_picture = args.duration is None
    if not from_picture and (not math.isfinite(args.duration) or args.duration <= 0):
        ap.error("duration must be finite and positive")
    if not args.print_duration and not args.music:
        ap.error("--music is required for export")
    with open(args.edit_list, encoding="utf-8-sig") as f:
        data = json.load(f)
    if not data["segments"]:
        ap.error("edit list must contain segments")

    segments = []
    elapsed = Fraction(0)
    for segment in data["segments"]:
        path = os.path.join(os.path.abspath(args.segs), "seg%02d.mp4" % segment['i'])
        if not os.path.isfile(path):
            ap.error(f"missing rendered segment: {path}")
        duration_us = None
        if from_picture or args.print_duration:
            # The concat demuxer uses microseconds. Round cumulative boundaries
            # so that fractional frames do not introduce drift across many cuts.
            start_us = round(elapsed * 1_000_000)
            elapsed += picture_duration(path)
            duration_us = round(elapsed * 1_000_000) - start_us
        segments.append((path, duration_us))

    if args.print_duration:
        print(f"{float(elapsed):.6f}")
        return
    if args.output is None:
        args.output = "rough.mp4" if from_picture else "rough-200s.mp4"
    if queue_score:
        from beat_io import job_dir
        from beat_score import start_score
        requested = Path(args.output).resolve()
        job = job_dir(requested.parent/"score-runs")
        # Older callers still request the delivery name. Stage those bytes in
        # the grading job so a rejected cut cannot replace an approved export.
        if requested.name.casefold() in ("mashup.mp4", "mashup-200s.mp4"):
            args.output = str(job/"rough.mp4")
    dur = float(elapsed) if from_picture else args.duration
    if from_picture:
        args.no_pad = True
    if args.no_pad:
        output_dir = os.path.dirname(os.path.abspath(args.output))
        with tempfile.TemporaryDirectory(prefix=".amv-", dir=output_dir) as work:
            assemble(args, segments, dur, os.path.join(work, "concat.txt"), os.path.join(work, "output.mp4"))
    else:
        assemble(args, segments, dur, os.path.join(args.segs, "concat.txt"), args.output + ".tmp.mp4")
    if queue_score:
        video = Path(args.output).resolve()
        result = start_score(video, job, data)
        print(f"{result['status']} | {job/'score-report.json'}")
        if result["status"] == "rework_required":
            raise SystemExit(2)


def concat_picture_offset(concat_input):
    """Align the first video frame once, before filtering any of the shots."""
    probe = run(["ffprobe", "-v", "error", *concat_input, "-select_streams", "v:0",
                 "-show_entries", "format=start_time:stream=start_time", "-of", "json"],
                "probe concat start")
    timing = json.loads(probe.stdout)
    try:
        # FFmpeg subtracts the input start, which can include early AAC packets.
        offset = float(timing["format"]["start_time"]) - float(timing["streams"][0]["start_time"])
    except (KeyError, IndexError, TypeError, ValueError):
        return "0"
    return f"{offset:.6f}"


def assemble(args, segments, dur, lst, temporary):
    with open(lst, "w", encoding="utf-8") as f:
        for path, duration_us in segments:
            quoted = path.replace("\\", "/").replace("'", "'\\''")
            f.write(f"file '{quoted}'\n")
            if duration_us is not None:
                f.write(f"duration {duration_us / 1_000_000:.6f}\n")
    # 2026-12-05: no ending fade by default. The old code always faded out
    # over min(4.0, dur) seconds, which blackened the ending and broke T3
    # (ending brightness must be kept) on every export. Only fade when the
    # caller explicitly passes --fade-out; validate the length here so a
    # bad value fails loudly instead of producing a bad ending.
    fade_duration = getattr(args, "fade_out", 0.0) or 0.0
    if not math.isfinite(fade_duration) or fade_duration < 0 or fade_duration > dur:
        raise SystemExit(f"--fade-out must be between 0 and {dur} seconds")
    fade = (f"fade=t=out:st={dur - fade_duration:.6f}:d={fade_duration:.6f},format=yuv420p"
            if fade_duration > 0 else "format=yuv420p")
    concat_input = ["-f", "concat", "-safe", "0", "-i", lst]
    filters = ["-vf", fade]
    if args.no_pad:
        # A change of color properties can restart a filter graph mid-concat.
        # Keep its timestamps continuous across that boundary.
        concat_input = ["-itsoffset", concat_picture_offset(concat_input), *concat_input]
    else:
        filters = ["-vf", f"tpad=stop_duration={dur:.6f}:stop_mode=clone,{fade}",
                   "-af", "apad"]
    run(["ffmpeg", "-y", "-v", "error",
         *concat_input,
         "-i", args.music,
         *filters,
         "-map", "0:v:0", "-map", "1:a",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
         "-c:a", "aac", "-b:a", "192k",
         "-t", str(dur), "-threads", "2", temporary], "finalize")
    r = run(["ffprobe", "-v", "error", "-show_entries", "format=duration,size",
             "-show_entries", "stream=codec_type,width,height,r_frame_rate,codec_name,duration",
             "-of", "json", temporary], "verify")
    result = json.loads(r.stdout)
    streams = {s['codec_type']: s for s in result['streams']}
    if 'video' not in streams or 'audio' not in streams:
        raise SystemExit("final output must contain video and audio")
    rate_num, rate_den = map(int, streams['video']['r_frame_rate'].split('/'))
    tolerance = max(rate_den / rate_num, 0.05)
    if args.no_pad:
        for stream in result["streams"]:
            if stream["codec_type"] in ("video", "audio") and float(stream["duration"]) < dur - tolerance:
                raise SystemExit(f"--no-pad: {stream['codec_type']} covers {stream['duration']}s "
                                 f"of {dur}s. Prepare media covering the selected picture timeline.")
    picture_tolerance = max(0.001, 0.5 * rate_den / rate_num) if args.duration is None else tolerance
    for actual, allowed in [(result["format"]["duration"], tolerance),
                            (streams["video"]["duration"], picture_tolerance),
                            (streams["audio"]["duration"], tolerance)]:
        if abs(float(actual) - dur) > allowed:
            raise SystemExit(f"duration verification failed: expected {dur}, got {actual}")
    os.replace(temporary, args.output)
    print("done:", args.output)
    print(r.stdout)


if __name__ == "__main__":
    main()
