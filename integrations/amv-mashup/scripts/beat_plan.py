"""Place source actions on the edited soundtrack, on the output frame grid."""
from bisect import bisect_left
from collections import defaultdict
import math

from beat_media import video_seconds


def catalog(rows, clips, fps):
    shots, lengths = [], {}
    occupied = defaultdict(list)
    for row in rows:
        path = (clips / row["src"]).resolve()
        if not path.is_relative_to(clips) or not path.is_file():
            raise ValueError(f"Source outside the clip directory or missing: {row['src']}")
        if path not in lengths:
            lengths[path] = video_seconds(path)
        name = path.relative_to(clips).as_posix()
        lo = math.ceil(float(row["in"])*fps-1e-6)
        hi = math.floor(float(row["out"])*fps+1e-6)
        at = round(float(row["at"])*fps) if row.get("at") is not None else None
        if not (0 <= lo < hi <= math.floor(lengths[path]*fps+1e-6)) or (at is not None and not lo <= at < hi):
            raise ValueError(f"Unusable source interval or action in {name}: {row}")
        if any(lo < b and a < hi for a, b in occupied[name]):
            raise ValueError(f"Overlapping source intervals count the same footage twice: {name}")
        occupied[name].append((lo, hi))
        energy = float(row.get("energy", 0.5))
        if not 0 <= energy <= 1:
            raise ValueError(f"Energy must be between 0 and 1: {name}")
        tags = {}
        for key in ("face_closeup", "breath", "ending"):
            if key in row:
                if not isinstance(row[key], bool):
                    raise ValueError(f"Shot tag {key!r} must be true or false: {name}")
                tags[key] = row[key]
        if "motif" in row:
            if not isinstance(row["motif"], str):
                raise ValueError(f"Shot motif must be text: {name}")
            tags["motif"] = row["motif"]
        shots.append(dict(src=name, lo=lo, hi=hi, at=at, energy=energy,
                          action=row.get("action", ""), mood=row.get("mood", ""), **tags))
    if not shots:
        raise ValueError("No usable source intervals")
    return shots


def music_options(rows, cues, budget, length, fps, shots=None):
    parts = []
    for row in rows:
        a, b = round(float(row["start"])*fps), round(float(row["end"])*fps)
        if not 0 <= a < b <= length or (parts and a < parts[-1]["b"]):
            raise ValueError(f"Music phrases must be ordered, disjoint and inside the song: {row}")
        parts.append(dict(a=a, b=b, mood=row.get("mood", ""), keep=bool(row.get("keep")),
                          optional=bool(row.get("optional")), importance=row.get("importance", 1)))
    locked = {i for i, p in enumerate(parts) if p["keep"]}
    for cue in cues:
        t = round(float(cue["time"])*fps)
        if cue.get("kind", "hard") not in ("hard", "soft"):
            raise ValueError(f"Unknown cue kind: {cue}")
        hits = [i for i, p in enumerate(parts) if p["a"] <= t < p["b"]]
        if not hits:
            raise ValueError(f"Required music cue outside the selected phrases: {cue}")
        locked.add(hits[0])
    # Only an explicitly skippable phrase may be removed from inside an excerpt.
    options = set()
    all_ids = tuple(range(len(parts)))
    # Equal-length excerpts can require very different footage. Filter impossible
    # mood budgets before keeping a bounded set of alternatives at each length.
    available = defaultdict(int)
    for shot in shots or ():
        available[shot["mood"]] += shot["hi"]-shot["lo"]

    def fits(ids):
        if shots is None:
            return True
        needed = defaultdict(int)
        for idx in ids:
            p = parts[idx]
            if p["mood"]:
                needed[p["mood"]] += p["b"]-p["a"]
                if needed[p["mood"]] > available[p["mood"]]:
                    return False
        return True

    durations = {0: [()]}
    for j, part in enumerate(parts):
        removable = part["optional"] and j not in locked and j not in (0, len(parts)-1)
        next_lengths = {n: choices.copy() for n, choices in durations.items()} if removable else {}
        for current, choices in durations.items():
            length_if_kept = current+part["b"]-part["a"]
            if length_if_kept <= budget:
                bucket = next_lengths.setdefault(length_if_kept, [])
                for ids in choices:
                    if len(bucket) >= 8:
                        break
                    candidate = ids+(j,)
                    if fits(candidate):
                        bucket.append(candidate)
        durations = next_lengths
    options.update(ids for choices in durations.values() for ids in choices if ids)
    for i in all_ids:
        total = 0
        for j in range(i, len(parts)):
            total += parts[j]["b"]-parts[j]["a"]
            if total > budget:
                break
            if all(i <= k <= j for k in locked):
                options.add(tuple(range(i, j+1)))
    if not options:
        raise ValueError(f"No complete musical phrase fits {budget/fps:.3f}s of usable picture with the required cues")
    def rank(ids):
        return (ids[0] == 0 and ids[-1] == len(parts)-1,
                sum(parts[j]["b"]-parts[j]["a"] for j in ids),
                ids[-1] == len(parts)-1, -ids[0], ids)
    return [[parts[j] for j in ids] for ids in sorted(options, key=rank, reverse=True)]


def remap(parts, cues, fps):
    placed, moods, cursor = [], [], 0
    for p in parts:
        stop = cursor+p["b"]-p["a"]
        moods.append((cursor, stop, p["mood"]))
        for cue in cues:
            t = round(float(cue["time"])*fps)
            if p["a"] <= t < p["b"]:
                placed.append(dict(frame=cursor+t-p["a"], action=cue.get("action", ""),
                                   label=cue.get("label", ""), kind=cue.get("kind", "hard"), required=True,
                                   importance=cue.get("importance", 3)))
        cursor = stop
    placed.sort(key=lambda c: c["frame"])
    if len({c["frame"] for c in placed}) < len(placed):
        raise ValueError("Combine required cues landing on the same frame")
    return cursor, placed, moods


def source_start(shot, left, right, frame):
    if shot["at"] is None or not left <= frame < right:
        return None
    start = shot["at"] - (frame-left)
    return start if shot["lo"] <= start and start+right-left <= shot["hi"] else None


def place(shots, total, required, moods, attacks, fps, arc=None, loudest_frame=None,
          quiet_frame=None, final_hold_frames=None, face_target=None):
    """Search cuts and source assignments together; each approved interval is used once.

    With arc (template phases from template_arc.arc_phases), shot lengths are
    steered per phase: dense phases take shorter shots, the brake phase takes
    longer ones. All steering is soft penalties, so a required cue can still
    force a longer shot; without arc the search is unchanged.
    """
    pulse = {}
    for sec, strength in attacks:
        f = round(sec*fps)
        if 0 <= f < total:
            pulse[f] = max(strength, pulse.get(f, 0))
    beats = sorted(pulse)
    if not beats and not required:
        raise ValueError("No distinct music attacks; Muse can mark a heard soft cue for this passage")
    for c in required:
        if c["kind"] == "hard" and not any(abs(f-c["frame"]) <= 1 for f in beats):
            raise ValueError(f"Required hard cue {c['label'] or c['action']} has no measured attack near {c['frame']/fps:.3f}s")
    lens = [s["hi"]-s["lo"] for s in shots]
    mood_frames = defaultdict(int)
    for a, b, mood in moods:
        if mood:
            mood_frames[mood] += b-a
    for mood, needed in mood_frames.items():
        available = sum(length for s, length in zip(shots, lens) if s["mood"] == mood)
        if available < needed:
            raise ValueError(f"{mood!r} needs {needed/fps:.3f}s of picture; short by {(needed-available)/fps:.3f}s")
    for cue in required:
        mood = next(m for a, b, m in moods if a <= cue["frame"] < b)
        if not any(s["at"] is not None and (not cue["action"] or s["action"] == cue["action"])
                   and (not mood or s["mood"] == mood) for s in shots):
            raise ValueError(f"No shot for {cue['action'] or 'marked action'} at {cue['frame']/fps:.3f}s ({mood})")
    # Each state is (cost, next frame, used shot IDs, ordered segments).
    beam = [(0., 0, frozenset(), [])]
    best_cost, best_path = float("inf"), None
    boundaries = {a for a, _, _ in moods} | {b for _, b, _ in moods}
    face_tagged = any(s.get("face_closeup") for s in shots)
    for depth in range(len(shots)):
        frontier = {}
        for cost, left, used, path in beam:
            if cost >= best_cost:
                continue
            future = [c for c in required if c["frame"] >= left]
            nearby = beats[bisect_left(beats, left):bisect_left(beats, left+4*fps)]
            density = min(1., sum(pulse[f] for f in nearby)/7)
            pace = fps*(5.3-4.1*density)
            phase = None
            pace_lo, pace_hi = None, None
            if arc:
                phase = next((p for p in arc if p["start"] <= left < p["end"]), arc[-1])
                if phase["shot_min_s"] is not None:
                    pace_lo = phase["shot_min_s"]*fps
                if phase["shot_max_s"] is not None:
                    pace_hi = phase["shot_max_s"]*fps
                # 2026-12-05: aim at the template density, not at its shot
                # ceiling. The old code clamped the energy-derived pace
                # (about 1.2 s in a dense passage) down to shot_max (0.8 s
                # in the dense phase), so the planner preferred ~0.8 s shots
                # and could never reach 2.0-2.3 cuts/s (max ~1.25/s) --
                # exactly the V9 (1.23) / V10 (1.48) shortfall. The
                # template's cuts_per_s range gives the target directly:
                # dense 2.0-2.3 -> ~0.47 s / ~11 frames at 24 fps, which
                # is inside 0.4-0.8 s and above the 8-frame minimum, so
                # 24 fps can reach the density without aligning to every
                # eighth note (only required hard cues stay hard).
                cuts = phase.get("cuts")
                if cuts:
                    lo_c, hi_c = cuts
                    if lo_c and hi_c:
                        target = fps / ((lo_c + hi_c) / 2)
                        if pace_lo is not None:
                            target = max(target, pace_lo)
                        if pace_hi is not None:
                            target = min(target, pace_hi)
                        pace = target
            # Ends windows use the unclamped pace: clamping it would hide
            # phrase ends and force the search into dead ends.
            pivot = bisect_left(beats, left+pace)
            music_ends = beats[max(0, pivot-2):pivot+3]
            phrase_ends = [b for a, b, _ in moods if left < b <= left+2*pace]
            # Phase boundaries are always candidate ends: without them the
            # beam can only step at the (short) template pace and never finds
            # the long segment a tight shot budget requires.
            phase_ends = [p["end"] for p in arc if left < p["end"]] if arc else []
            approach = set()
            if future:
                first = future[0]
                for j, sh in enumerate(shots):
                    if j not in used and sh["at"] is not None and (not first["action"] or sh["action"] == first["action"]):
                        approach.add(first["frame"]-(sh["at"]-sh["lo"]))
                approach = sorted(approach, key=lambda t: abs(t-(left+pace)))[:3]
            for j, s in enumerate(shots):
                if j in used:
                    continue
                shot_pace = pace
                if pace_lo is not None:
                    shot_pace = max(shot_pace, pace_lo)
                if pace_hi is not None:
                    shot_pace = min(shot_pace, pace_hi)
                if s.get("breath") and arc:
                    # Breath shots only in the brake phase or at a phrase boundary.
                    in_brake = phase is not None and phase["phase"] in ("刹车/呼吸段", "brake")
                    if not in_brake and left not in boundaries:
                        continue
                    shot_pace = min(max(shot_pace, 2.0*fps), 3.0*fps)
                cap = min(total, left+lens[j])
                ends = {cap, round(left+shot_pace), *music_ends, *phrase_ends, *approach, *phase_ends}
                if future:
                    ends.add(future[0]["frame"])
                    if s["at"] is not None:
                        ends.add(future[0]["frame"]+s["hi"]-s["at"])
                for right in sorted(ends):
                    if not left < right <= cap or (right != total and right-left < max(2, fps//3)):
                        continue
                    # 2026-12-05: template shot_max is a hard cap, not a
                    # soft preference. Without it the beam could pick one
                    # 106-frame segment to bridge a whole phase tail
                    # (real V9 replan: dense tail 849-955, brake 149 and
                    # 172 frames) because that one long step advances
                    # furthest, even though its pace penalty is huge --
                    # the beam keeps furthest-advanced states and the
                    # long path survives. Capping at shot_max forces the
                    # planner to actually cut, which is what "finer"
                    # means. The final segment (right == total) is
                    # exempt: the close has no shot_max and must cover
                    # the tail.
                    if (arc and phase is not None
                            and phase.get("shot_max_s") is not None
                            and right != total
                            and right-left > phase["shot_max_s"]*fps):
                        continue
                    if arc and s.get("ending") and right != total:
                        # An ending-tagged shot is reserved for the close.
                        continue
                    if len(future) > 1 and future[1]["frame"] < right:
                        continue
                    if arc and right == total:
                        # The export must close on an ending-tagged shot, else a
                        # face close-up — but only when one can cover this length;
                        # otherwise degrade gracefully instead of failing the plan.
                        span = right-left
                        ending_pool = [k for k, s2 in enumerate(shots)
                                       if k not in used and s2.get("ending") and lens[k] >= span]
                        face_pool = [k for k, s2 in enumerate(shots)
                                     if k not in used and s2.get("face_closeup") and lens[k] >= span]
                        if ending_pool and not s.get("ending"):
                            continue
                        if not ending_pool and face_pool and not s.get("face_closeup"):
                            continue
                    cue = future[0] if future and future[0]["frame"] < right else None
                    span_moods = {m for a, b, m in moods if m and left < b and a < right}
                    if span_moods and span_moods != {s["mood"]}:
                        continue
                    mood = s["mood"] if span_moods else ""
                    start = None
                    if cue:
                        if cue["action"] and s["action"] != cue["action"]:
                            continue
                        start = source_start(s, left, right, cue["frame"])
                        if start is None:
                            continue
                    elif s["at"] is not None:
                        handle = min(max(2, fps//6), (right-left)//3)
                        low = left+max(handle, right-left-(s["hi"]-s["at"]))
                        high = min(right-handle-1, left+s["at"]-s["lo"])
                        eligible = beats[bisect_left(beats, low):bisect_left(beats, high+1)]
                        if eligible:
                            mid = left+0.45*(right-left)
                            hit = max(eligible, key=lambda t: pulse[t]-0.22*abs(t-mid)/(right-left))
                            cue = dict(frame=hit, action="", label="motion", kind="hard", required=False)
                            start = source_start(s, left, right, hit)
                    if start is None:
                        start = s["lo"]+(lens[j]-(right-left))//2
                        if left in pulse and path:
                            cue = dict(frame=left, action="", label="cut", kind="cut", required=False)
                    piece = dict(i=depth, src=s["src"], src_start=start/fps, dur=(right-left)/fps,
                                 shot=j, left=left, right=right, mood=mood, cue=cue)
                    # 2026-12-05: dense phase soft alignment. Ordinary
                    # cuts in a dense phase (template >= 2.0 cuts/s) do
                    # not need to land on a detected attack: at
                    # BPM 103.4 an eighth note is ~7 frames, a quarter
                    # ~14 frames, and the 2.0-2.3 target needs ~11-frame
                    # shots -- between the two grids. The old 0.12 vs
                    # 0.32 beat bonus made the planner always pick the
                    # 14-frame beat-aligned cut (density 1.64 on real
                    # V9), even though its pace penalty was higher.
                    # Required hard cues are still hard (checked above);
                    # only ordinary cuts are softened here, and only in
                    # the dense phase.
                    dense = bool(arc and phase is not None and phase.get("cuts")
                                 and phase["cuts"][0] >= 1.9)
                    pace_weight = 3.0 if dense else 1.0
                    penalty = (pace_weight * ((right-left-shot_pace)/shot_pace)**2
                               + abs(s["energy"]-density)*0.4)
                    penalty += 0.12 if right in pulse or right == total or dense else 0.32
                    penalty += 0 if cue and cue["kind"] != "cut" else (0.25 if cue else 0.8)
                    # Template steering is advisory: cap its total per-segment
                    # penalty so the beam never prunes the only feasible path
                    # when the footage cannot support the template density.
                    tpl_penalty = 0.0
                    if arc and phase is not None:
                        span = right-left
                        if phase["shot_min_s"] is not None and span < phase["shot_min_s"]*fps:
                            tpl_penalty += ((phase["shot_min_s"]*fps-span)/(phase["shot_min_s"]*fps))**2
                        if phase["shot_max_s"] is not None and span > phase["shot_max_s"]*fps:
                            tpl_penalty += 0.5*((span-phase["shot_max_s"]*fps)/(phase["shot_max_s"]*fps))**2
                        if (phase["phase"] in ("刹车/呼吸段", "brake") and quiet_frame is not None
                                and not left <= quiet_frame < right):
                            tpl_penalty += 0.2
                    if arc and right == total and final_hold_frames:
                        span = right-left
                        tpl_penalty += 0.5*((span-final_hold_frames)/final_hold_frames)**2
                    if loudest_frame is not None and left <= loudest_frame < right:
                        tpl_penalty += 0.3*(1-s["energy"])
                    if (face_target is not None and face_tagged and not s.get("face_closeup")
                            and path):
                        running = sum(1 for p in path if shots[p["shot"]].get("face_closeup"))/len(path)
                        if running < face_target:
                            tpl_penalty += 0.15
                    penalty += min(tpl_penalty, 0.5)
                    new_cost = cost+penalty
                    new_used = used | {j}
                    key = (right, new_used)
                    if right == total:
                        if new_cost < best_cost:
                            best_cost, best_path = new_cost, path+[piece]
                    elif key not in frontier or new_cost < frontier[key][0]:
                        frontier[key] = (new_cost, right, new_used, path+[piece])
        if not frontier:
            break
        # With a template the beam must keep states that have covered ground:
        # short preferred paces otherwise crowd out the long segments a tight
        # shot budget needs to finish the timeline. Keep the cheapest states
        # plus the furthest-advanced ones, so a path that spent its budget
        # on dense short cuts is not the only survivor.
        width = 60 if arc else 20
        progress = 0.2
        ranked = sorted(frontier.values(), key=lambda v: v[0]+progress*(total-v[1])/(4*fps))
        beam = ranked[:width]
        if arc:
            seen = {(v[1], v[2]) for v in beam}
            for v in sorted(frontier.values(), key=lambda v: -v[1]):
                if len(beam) >= width+width//3:
                    break
                if (v[1], v[2]) not in seen:
                    seen.add((v[1], v[2]))
                    beam.append(v)
    if best_path is None:
        raise ValueError("Shot handles or mood/action labels cannot cover all required cues and the complete phrase")
    return best_path
