#!/usr/bin/env python3
"""Render one MP4 per segment from an edit list, ffmpeg only.

Usage:
    python render_segments.py <edit-list.json> --clips ./clips --out ./segs

Edit-list segment fields used: i, dur, src (clip filename under --clips),
src_start. Optional per-segment crop: bcrop/tcrop fractions (top/bottom
cut, e.g. to remove burned-in subtitles).

Per-segment filter chain: normalize fps to 24 first, brighten
(eq=brightness=0.06:contrast=1.06:saturation=1.10), pad non-16:9 sources to
1920x1080 with black bars. Output: libx264, veryfast, crf 23, yuv420p.
Segments are rendered again so changes to the edit list take effect.

Framing (--zoom, default static): the old alternating slow zoom
(zoompan 1.00 -> 1.04) is OFF by default. Measured 2026-12-02 on the
Umbrella rebuild: the per-frame zoompan resample rounds the crop window
to whole pixels, which flickers ~1 px/frame on high-contrast anime line
art and reads as shake (worst segment mean MAD 2.11 vs 0.02 static).
Pass --zoom zoom to restore the old push-in/pull-out look.

Stabilization (--stabilize): optional vidstab two-pass per segment
(detect -> transform, smoothing=12, optzoom=1, crop=keep), for sources
that are genuinely shaky. On the Umbrella anime sources it added nothing
over static framing (MAD identical to the plain static render), because
the shake was the zoompan, not the source; use it only when the source
itself shakes. Transform files go to --trf-dir (default <out>/trf).
"""
import argparse, json, os, subprocess, sys


def run(cmd, label):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print(f"FAIL {label}\n{r.stderr[-2000:]}", file=sys.stderr)
        raise SystemExit(1)
    return r


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("edit_list")
    ap.add_argument("--clips", default="./clips")
    ap.add_argument("--out", default="./segs")
    ap.add_argument("--width", type=int, default=1920)
    ap.add_argument("--height", type=int, default=1080)
    ap.add_argument("--fps", type=int, default=24)
    ap.add_argument("--zoom", choices=("static", "zoom"), default="static",
                    help="static: no push-in (default, no zoompan shake); "
                         "zoom: old alternating 1.00<->1.04 zoompan")
    ap.add_argument("--stabilize", action="store_true",
                    help="vidstab two-pass per segment (for genuinely shaky sources)")
    ap.add_argument("--trf-dir", default=None,
                    help="where vidstab transform files go (default: <out>/trf)")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    trf_dir = args.trf_dir or os.path.join(args.out, "trf")
    if args.stabilize:
        os.makedirs(trf_dir, exist_ok=True)
    with open(args.edit_list, encoding="utf-8-sig") as f:
        data = json.load(f)
    segs = data["segments"]
    w, h, fps = args.width, args.height, args.fps
    if w <= 0 or h <= 0 or w % 2 or h % 2 or fps <= 0:
        ap.error("width and height must be positive even numbers; fps must be positive")
    if not segs or len({s['i'] for s in segs}) != len(segs):
        ap.error("segments must be nonempty and have unique i values")
    if any(type(s['i']) is not int or s['i'] < 0 for s in segs):
        ap.error("segment i must be a nonnegative integer")
    elapsed = 0.0
    previous_frame = 0
    for s in segs:
        i, dur = s["i"], s["dur"]
        elapsed += dur
        end_frame = int(round(elapsed * fps))
        frames = end_frame - previous_frame
        previous_frame = end_frame
        if dur <= 0 or frames <= 0 or s['src_start'] < 0:
            ap.error(f"invalid duration/start for segment {i}")
        out = os.path.join(args.out, f"seg{i:02d}.mp4")
        source_name = s.get("src") or s.get("clip")
        if not source_name:
            ap.error(f"segment {i} requires src (or legacy clip)")
        src = os.path.join(args.clips, source_name)
        if not os.path.isfile(src):
            ap.error(f"source clip does not exist: {src}")
        probe = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                     "-of", "csv=p=0", src], f"probe {src}")
        if s['src_start'] + frames / fps > float(probe.stdout.strip()) + 0.0001:
            ap.error(f"source clip too short for segment {i}")
        # per-segment crop: cut top/bottom fractions (subtitles, letterbox)
        bcrop = s.get("bcrop", 0.0)
        tcrop = s.get("tcrop", 0.0)
        if min(bcrop, tcrop) < 0 or bcrop + tcrop >= 1:
            ap.error(f"invalid crop for segment {i}")
        if bcrop or tcrop:
            precrop = (f"crop=iw:ih*(1-{bcrop}-{tcrop}):0:ih*{tcrop}")
        else:
            precrop = "null"
        base_vf = (f"{precrop},fps={fps},"
                   f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
                   f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black,"
                   f"eq=brightness=0.06:contrast=1.06:saturation=1.10")
        # Framing: zoompan is OFF by default (--zoom static). The old
        # alternating 1.00<->1.04 push-in resamples every frame and rounds
        # the crop window to whole pixels, which flickers ~1 px/frame on
        # high-contrast anime line art and reads as shake. Measured
        # 2026-12-02 across V6, V9 and Umbrella V1 (same windows, finished
        # vs source with a static chain): finished mean MAD up to 14x the
        # source (V6 seg20: 1.046 vs 0.073), jitter index up to 12x
        # (Umbrella seg30: 1.729 vs 0.146; V9 seg54 smooth pan: 1.994 vs
        # 0.181). --zoom zoom restores the old look.
        zoom_vf = ""
        if args.zoom == "zoom":
            if i % 2 == 0:
                zoom_vf = (f",zoompan=z='min(1.0+0.0016*on,1.04)':x='iw/2-(iw/zoom/2)'"
                           f":y='ih/2-(ih/zoom/2)':d=1:s={w}x{h}:fps={fps}")
            else:
                zoom_vf = (f",zoompan=z='max(1.04-0.0016*on,1.0)':x='iw/2-(iw/zoom/2)'"
                           f":y='ih/2-(ih/zoom/2)':d=1:s={w}x{h}:fps={fps}")
        if args.stabilize:
            # vidstab two-pass (Umbrella v2 recipe): detect on the same
            # base chain, then transform with smoothing=12, optzoom=1,
            # crop=keep. The tail re-times frames exactly (setpts=N/fps/TB)
            # and guarantees the exact output size.
            trf = os.path.join(trf_dir, f"seg{i:02d}.trf")
            detect_vf = (f"{base_vf}{zoom_vf},vidstabdetect=shakiness=8:accuracy=10"
                         f":stepsize=6:mincontrast=0.3:result={trf}")
            run(["ffmpeg", "-y", "-v", "error",
                 "-ss", str(s["src_start"]), "-t", str(dur), "-i", src,
                 "-vf", detect_vf, "-frames:v", str(frames),
                 "-f", "null", "-"], f"stab-detect seg{i:02d}")
            vf = (f"{base_vf}{zoom_vf},vidstabtransform=input={trf}:smoothing=12"
                  f":optzoom=1:zoomspeed=0.1:crop=keep:interpol=bicubic,"
                  f"setpts=N/{fps}/TB,"
                  f"scale={w}:{h}:force_original_aspect_ratio=increase,"
                  f"crop={w}:{h},setsar=1,format=yuv420p")
        else:
            vf = f"{base_vf}{zoom_vf},format=yuv420p,setpts=PTS-STARTPTS"
        # NOTE (local fix 2026-11-29, V6): three timestamp hygiene fixes.
        # (1) -map_chapters -1 is REQUIRED: animeclips.online sources carry
        # chapter metadata (e.g. "Part B - Fujiwara Chika Really Wants To
        # Eat"); ffmpeg's MP4 muxer writes chapters as a tx3g text track
        # in the output, and that track's duration (chapter end minus the
        # -ss seek offset) can exceed the video duration, inflating the
        # container duration (V6: 7 segs, +4.514s total). The concat
        # demuxer then starts every later segment late and assemble.py
        # -t 200 cuts the tail of the last segment (V6 lost 108 frames /
        # 4.5s this way). (2) -map 0:v maps video only (no audio/data).
        # (3) setpts re-bases video timestamps to 0 so the video track
        # duration == dur exactly. Frames themselves are unchanged.
        cmd = ["ffmpeg", "-y", "-v", "error",
               "-ss", str(s["src_start"]),
               * (["-t", str(dur)] if args.stabilize else []),
               "-i", src,
               "-map", "0:v", "-map_chapters", "-1",
               "-vf", vf, "-frames:v", str(frames),
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
               "-threads", "2", "-an", out + ".tmp.mp4"]
        run(cmd, f"seg{i:02d}")
        probe = run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                     "-show_entries", "stream=nb_frames", "-of", "csv=p=0",
                     out + ".tmp.mp4"], f"verify seg{i:02d}")
        if int(probe.stdout.strip()) != frames:
            raise SystemExit(f"seg{i:02d}: rendered frame count differs from edit list")
        os.replace(out + ".tmp.mp4", out)
        if (i + 1) % 10 == 0:
            print(f"rendered {i + 1}/{len(segs)}", flush=True)
    print("all segments rendered")


if __name__ == "__main__":
    main()
