"""Media measurements for the optional action-to-music workflow."""
import json
import math
import subprocess

import numpy as np

SR = 24000
HOP = 120


def output(*args):
    result = subprocess.run(list(map(str, args)), capture_output=True)
    if result.returncode:
        raise ValueError(result.stderr.decode("utf-8", "replace")[-1500:] or f"{args[0]} failed")
    return result.stdout


def audio(path):
    raw = output("ffmpeg", "-v", "error", "-nostdin", "-i", path, "-map", "0:a:0",
                 "-ac", 1, "-ar", SR, "-f", "f32le", "-")
    return np.frombuffer(raw, dtype="<f4")


def audible(samples):
    return bool(len(samples) and max(abs(float(samples.min())), abs(float(samples.max()))) >= 0.0001)


def proxy_size(width, height):
    if width >= height:
        return 80, max(12, 2*round(40*height/width))
    return max(12, 2*round(40*width/height)), 80


def onsets(y):
    """Return measured attacks in seconds with relative strength, without imposing a BPM."""
    if len(y) < 1024 or np.max(np.abs(y)) < 0.0001:
        return []
    win = np.hanning(1024)
    windows = np.lib.stride_tricks.sliding_window_view(np.pad(y, 512), 1024)[::HOP]
    flux = np.empty(len(windows), dtype=float)
    previous = np.zeros(256)
    for j in range(0, len(windows), 512):
        spectrum = np.abs(np.fft.rfft(windows[j:j+512] * win))[:, 2:258]
        bands = np.log1p(spectrum)
        delta = np.diff(bands, axis=0, prepend=previous[None, :])
        flux[j:j+len(bands)] = np.maximum(delta, 0).sum(axis=1)
        previous = bands[-1]
    width = min(len(flux), 65)
    score = flux - 0.8 * np.convolve(flux, np.ones(width) / width, mode="same")
    # A quiet sustained bed often has many small local maxima. Compare each
    # candidate with its own four-second musical neighbourhood.
    neighbourhood = max(1, round(2*SR/HOP))
    threshold = np.empty_like(score)
    for i in range(0, len(score), neighbourhood):
        local = score[max(0, i-neighbourhood):i+2*neighbourhood]
        median = np.median(local)
        threshold[i:i+neighbourhood] = max(0.015, np.percentile(local, 98),
                                           median+6*np.median(np.abs(local-median)))
    peaks = np.flatnonzero((score >= np.r_[0, score[:-1]]) &
                           (score > np.r_[score[1:], 0]) & (score > threshold))
    taken = np.zeros(len(score), dtype=bool)
    found = []
    scale = max(np.percentile(score[peaks], 90), 0.001) if len(peaks) else 1
    for i in peaks[np.argsort(-score[peaks], kind="stable")]:
        if taken[i] or i * HOP < SR * 0.04 or i * HOP >= len(y) - SR * 0.04:
            continue
        found.append((i * HOP / SR, min(1., float(score[i] / scale))))
        taken[max(0, i-20):i+21] = True
    return sorted(found)


def phrase_suggestions(y, fps):
    """Suggest low-energy boundaries. Muse can replace them with heard phrase endings."""
    total = len(y) / SR
    end = math.floor(total * fps + 1e-6) / fps
    if end <= 0:
        raise ValueError("Music is shorter than one output frame")
    block = SR // 10
    chunks = y[:len(y)//block*block].reshape(-1, block)
    level = np.mean(chunks**2, axis=1) if len(chunks) else np.array([0.])
    edges = [0.]
    while end - edges[-1] > 11:
        lo, hi = int((edges[-1]+5.5)*10), min(len(level), int((edges[-1]+10)*10))
        if hi <= lo:
            break
        target = edges[-1] + 8
        options = np.arange(lo, hi)
        cost = level[lo:hi] / max(float(np.max(level[lo:hi])), 1e-8)
        cost += np.abs(options/10-target) * 0.08
        edges.append(round((lo+int(np.argmin(cost)))/10*fps)/fps)
    return [{"start": a, "end": b} for a, b in zip(edges, edges[1:]+[end])]


def video_seconds(path):
    data = json.loads(output("ffprobe", "-v", "error", "-select_streams", "v:0",
                             "-show_entries", "stream=duration:stream_tags=DURATION", "-of", "json", path))
    if not data["streams"]:
        raise ValueError(f"No picture in {path}")
    stream = data["streams"][0]
    if stream.get("duration") not in (None, "N/A"):
        return float(stream["duration"])
    tag = stream.get("tags", {}).get("DURATION")
    if tag:
        h, m, s = tag.split(":")
        return int(h)*3600 + int(m)*60 + float(s)
    packets = json.loads(output("ffprobe", "-v", "error", "-select_streams", "v:0",
                                "-show_packets", "-show_entries", "packet=pts_time,duration_time",
                                "-of", "json", path))["packets"]
    spans = [(float(p["pts_time"]), float(p["duration_time"]) if p.get("duration_time") not in (None, "N/A") else 0.)
             for p in packets if p.get("pts_time") not in (None, "N/A")]
    if not spans:
        raise ValueError(f"Cannot measure picture in {path}")
    return max(t+d for t, d in spans) - min(t for t, _ in spans)


def proxy(path, rate, start, duration, size):
    w, h = size
    vf = (f"fps={rate},scale={w}:{h}:force_original_aspect_ratio=decrease,"
          f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,format=gray")
    raw = output("ffmpeg", "-v", "error", "-nostdin", "-ss", f"{start:.9f}", "-i", path,
                 "-map", "0:V:0", "-t", f"{duration:.9f}", "-vf", vf,
                 "-threads", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-")
    return np.frombuffer(raw, np.uint8).reshape(-1, h, w)


def motion(frames):
    if len(frames) == 0:
        return np.empty(0)
    delta = np.abs(np.diff(frames.astype(np.int16), axis=0, prepend=frames[:1]))
    return delta.mean(axis=(1, 2))


def scan_shots(path, name, fps, size):
    seconds = video_seconds(path)
    rate = min(6, fps)
    scores = []
    last = None
    for start in range(0, math.ceil(seconds), 30):
        frames = proxy(path, rate, start, min(30, seconds-start), size)
        if not len(frames):
            continue
        values = motion(frames)
        if last is not None:
            values[0] = np.abs(frames[0].astype(np.int16)-last).mean()
        last = frames[-1].astype(np.int16)
        scores.extend(values)
    if not scores:
        return []
    scores = np.array(scores)
    cuts = np.flatnonzero(scores > max(34., np.median(scores)*5)) / rate
    edges = [0., *[float(t) for t in cuts if 0 < t < seconds], seconds]
    shots = []
    for lo, hi in zip(edges, edges[1:]):
        parts = np.linspace(lo, hi, max(1, math.ceil((hi-lo)/9))+1)
        for a, b in zip(parts, parts[1:]):
            if b-a < max(0.4, 5/fps):
                continue
            first, stop = math.ceil((a+0.16)*rate), min(len(scores), math.floor((b-0.16)*rate)+1)
            if stop <= first:
                continue
            peak = first+int(np.argmax(scores[first:stop]))
            shot = {"src": name, "in": float(a), "out": float(b), "energy": 0.}
            if scores[peak] >= 1.4:
                begin = max(math.ceil(a*fps), round((peak/rate-0.32)*fps))
                until = min(math.floor(b*fps), round((peak/rate+0.32)*fps)+1)
                detail = motion(proxy(path, fps, begin/fps, (until-begin)/fps, size))
                if len(detail) >= 3 and detail[1:-1].max() > 0.65:
                    idx = 1+int(np.argmax(detail[1:-1]))
                    shot.update(at=(begin+idx)/fps, energy=round(min(1., float(detail[idx])/20), 3))
            if "at" not in shot:
                if shots and shots[-1]["src"] == name and "at" not in shots[-1] and a > lo:
                    continue
                shot["out"] = min(float(b), float(a)+3)
            shots.append(shot)
    return shots


def edited_music(source, ranges, fps, dest):
    # Merge contiguous phrases before trimming, to avoid audible joins inside a passage.
    merged = []
    for a, b in ranges:
        if merged and a == merged[-1][1]:
            merged[-1][1] = b
        else:
            merged.append([a, b])
    filters = []
    for i, (a, b) in enumerate(merged):
        length = (b-a)/fps
        chain = f"[0:a:0]asetpts=PTS-STARTPTS,atrim=start={a/fps:.9f}:end={b/fps:.9f},asetpts=PTS-STARTPTS"
        if a:
            chain += f",afade=t=in:d={min(0.008, length/4):.6f}"
        fade = min(0.008, length/4)
        chain += f",afade=t=out:st={length-fade:.6f}:d={fade:.6f}"
        filters.append(chain+f"[p{i}]")
    labels = "".join(f"[p{i}]" for i in range(len(merged)))
    filters.append(labels + f"concat=n={len(merged)}:v=0:a=1[music]")
    output("ffmpeg", "-y", "-v", "error", "-nostdin", "-i", source, "-filter_complex",
           ";".join(filters), "-map", "[music]", "-ar", 48000, "-c:a", "pcm_s24le", dest)


def normalized(frames):
    vals = frames.astype(np.float32)
    vals -= vals.mean(axis=(-2, -1), keepdims=True)
    return vals / np.maximum(vals.std(axis=(-2, -1), keepdims=True), 3.)


def observed_action(source, source_at, exported, target, left, right, predicted, fps, size, export_lead=0.):
    """Locate the source action independently in decoded output; reject ambiguous matches."""
    lead = min(2, source_at)
    ref = proxy(source, fps, (source_at-lead)/fps, (lead+3)/fps, size)
    if len(ref) <= lead:
        return None, "source action unavailable"
    lo = max(left, min(target, predicted)-fps)
    hi = min(right, max(target, predicted)+fps+1)
    clip = proxy(exported, fps, lo/fps+export_lead, (hi-lo)/fps, size)
    if not len(clip):
        return None, "empty export window"
    offsets = [k for k in range(-lead, len(ref)-lead) if left <= predicted+k < right]
    if len(offsets) < 2:
        return None, "short reference"
    positions = np.arange(max(0, -min(offsets)), len(clip)-max(offsets))
    if not len(positions):
        return None, "short export window"
    # Model the renderer's centered 0–4% zoom and normalize its brightness adjustment.
    h, w = clip.shape[1:]
    oy, ox = np.mgrid[2:h-2, 2:w-2]
    observed = normalized(clip[:, 2:-2, 2:-2])
    best = np.full(len(positions), np.inf)
    for zoom in (1., 1.02, 1.04):
        y = (oy-(h-1)/2)/zoom+(h-1)/2
        x = (ox-(w-1)/2)/zoom+(w-1)/2
        iy, ix = y.astype(int), x.astype(int)
        fy, fx = y-iy, x-ix
        scaled = (ref[:, iy, ix]*(1-fy)*(1-fx) + ref[:, iy+1, ix]*fy*(1-fx) +
                  ref[:, iy, ix+1]*(1-fy)*fx + ref[:, iy+1, ix+1]*fy*fx)
        template = normalized(scaled)
        err = np.zeros(len(positions))
        for k in offsets:
            err += np.mean((observed[positions+k]-template[lead+k])**2, axis=(1, 2))
        best = np.minimum(best, err/len(offsets))
    i = int(np.argmin(best))
    other = best[np.abs(positions-positions[i]) > 1]
    if best[i] > 0.42 or not len(other) or other.min()-best[i] < max(0.0008, best[i]*0.04):
        return None, "ambiguous visual match"
    return int(lo+positions[i]), "source frames matched"
