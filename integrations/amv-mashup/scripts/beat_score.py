"""Grade the exact exported picture and soundtrack before delivery."""
from contextlib import closing
from fractions import Fraction
import json
import math
from pathlib import Path
import re
import shutil
import sqlite3

from beat_check import inspect_export, tracks
from beat_io import digest, read, save
from beat_media import audio, audible, phrase_suggestions, video_seconds
from review_policy import (BUDGET_V5, MAX_PRODUCTION, PUBLISH_MARK, decide,
                           technical_reasons, timing_reasons)


VERSION = 5
RUBRIC = read(Path(__file__).resolve().parents[1]/"templates"/"score-rubric-v4.json")
PASS_MARK = 60
BUDGET = {"emotion": 36, "timing": Fraction(63, 2), "pacing": Fraction(27, 2), "stability": 9}
LOSS = {"none": 0, "minor": Fraction(1, 5), "clear": Fraction(3, 5), "severe": 1}
IMPACT = {"none": "音画关系成立", "minor": "轻微偏差，乐句表达完整",
          "clear": "局部推进或落点明显脱节", "severe": "指定落点漏接或整句转折落空"}
BONUS = ("musical_echo", "editorial_meaning")
AWARD = ("常规完成", "局部呼应", "相邻画面产生联系", "整句铺垫与回应", "关键转折增加含义", "贯穿全片的铺垫、变化与回收")

# Timing used to split its 31.5-point budget over however many cues the plan
# marked required, so one missed cue cost ~2.25 points on a 14-cue plan and
# ~0.43 on a 74-cue plan for the same millisecond error. The budget is now
# spread over a fixed reference of 48 importance points (16 required cues at
# importance 3, about 2 points per required cue — the same order as one
# stability phrase unit at 9/5 = 1.8). A plan with fewer cues stakes less
# timing budget; a plan with more has its timing loss capped at the budget.
# The per-unit cost of the same millisecond error is identical in every plan.
TIMING_REFERENCE_TOTAL = 48


def seconds(value, limit, name):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= limit:
        raise ValueError(f"{name} must be a time on this export (0–{limit:.6f}s)")
    return value


def importance(value):
    if type(value) is not int or value not in (1, 2, 3):
        raise ValueError("importance must be 1, 2 or 3")
    return value


def words(row, *fields):
    if not isinstance(row, dict):
        raise ValueError("An observation must be a JSON object or null")
    for key in fields:
        if not isinstance(row.get(key), str) or not row[key].strip():
            raise ValueError(f"Review needs a non-empty {key}")


def planned_map(plan, events):
    fps = plan["fps"]
    phrases, cursor = [], 0
    for phrase in plan.get("music_phrases", []):
        end = cursor + phrase["b"] - phrase["a"]
        phrases.append(dict(start=cursor/fps, end=end/fps, music=phrase.get("mood", ""),
                            importance=phrase.get("importance", 1)))
        cursor = end
    measured = {e["i"]: e for e in events}
    marked = [s for s in plan["segments"] if s.get("cue")]
    cues = []
    for s in marked:
        c = s["cue"]
        e = measured.get(s["i"], {})
        cue = dict(time=c["frame"]/fps, kind=c["kind"], music=c.get("label") or c.get("action") or c["kind"],
                   importance=c.get("importance", 3 if c.get("required") else 1),
                   required=bool(c.get("required")), check_status=e.get("status"))
        if e.get("status") in ("pass", "off_beat") and e.get("audio") is not None and e.get("visual") is not None:
            cue["measurement"] = dict(heard=e["audio"], seen=e["visual"], action=e.get("action") or c["kind"],
                                      method=e["reason"])
        cues.append(cue)
    return phrases, cues


def make_targets(video, plan, events, issues, mood_notes=()):
    duration = video_seconds(video)
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("The candidate must have a measurable picture duration")
    plan = plan or {}
    planned = plan.get("version") == 1 and plan.get("segments") and plan.get("fps")
    phrases, cues = planned_map(plan, events) if planned else ([], [])
    if plan.get("score_map") is not None:
        mapping = plan["score_map"]
        if not isinstance(mapping, dict) or not isinstance(mapping.get("phrases"), list) or not mapping["phrases"]:
            raise ValueError("A supplied score map needs a non-empty phrase list")
        phrases = mapping["phrases"]
        # A music map may add targets, never remove or overwrite the export's observations.
        planned_cues = tuple(cues)
        for raw in mapping.get("cues", []):
            t = seconds(raw["time"], duration, "cue")
            other = next((c for c in planned_cues if abs(c["time"]-t) <= .002), None)
            if other:
                other["importance"] = max(other["importance"], importance(raw.get("importance", 1)))
                continue
            cues.append(dict(time=t, kind=raw["kind"], music=raw.get("music", ""),
                             importance=raw.get("importance", 1), required=True))
        cues.sort(key=lambda c: c["time"])
    if not phrases or plan.get("score_map") is not None:
        _, sound, _ = tracks(video)
        samples = audio(video) if sound else []
        if not audible(samples):
            if not issues:
                issues.append("成片缺少可听音轨，重新导入配乐并导出。")
        elif not phrases:
            phrases = phrase_suggestions(samples, plan.get("fps", 24))
            phrases = [p for p in phrases if p["start"] < duration]
            if phrases:
                phrases[-1]["end"] = duration
    phrases = phrases or [dict(start=0, end=duration)]
    units, cursor = [], 0.
    for i, p in enumerate(phrases):
        start = seconds(p["start"], duration, "phrase start")
        end = seconds(p["end"], duration+.002, "phrase end")
        if abs(start-cursor) > .002 or start >= end:
            raise ValueError("Score phrases must cover the final music in order without gaps or overlaps")
        end = min(end, duration)
        for cat in ("emotion", "pacing", "stability"):
            unit = dict(id=f"{cat}-{i}", category=cat, start=start, end=end, music=p.get("music", ""),
                        importance=1 if cat == "stability" else importance(p.get("importance", 1)))
            if cat == "emotion":
                label = (unit["music"] or "").strip()
                uncertain = not label or re.fullmatch(r"(?:bar|phrase|段|小节)[ _-]*\d+", label, re.I)
                key_phrase = any(c.get("required") and start <= c["time"] < end for c in cues)
                if uncertain or key_phrase or unit["importance"] >= 2 or any(
                        n["start"] < end and n["end"] > start for n in mood_notes):
                    unit["needs_follow_up"] = True
                    unit["prompt"] = "在本乐句内先后记录两处音乐和画面，说明情绪如何延续或转折。"
            units.append(unit)
        cursor = end
    if abs(cursor-duration) > .002:
        raise ValueError("Score phrases must cover the whole export")
    if not cues:
        cues = [dict(time=p["start"], kind="soft", music=p.get("music") or "进入、转折或释放",
                     importance=p.get("importance", 1)) for p in phrases]
    seen_targets = set()
    for i, c in enumerate(cues):
        t = seconds(c["time"], duration, "cue")
        phrase = next((p for p in phrases if p["start"] <= t < p["end"]), None)
        if phrase is None or t in seen_targets or c["kind"] not in ("hard", "cut", "soft"):
            raise ValueError("Use distinct hard, cut or soft cue targets inside the final phrases")
        seen_targets.add(t)
        unit = dict(id=f"timing-{i}", category="timing", start=phrase["start"], end=min(phrase["end"], duration),
                    target=t, kind=c["kind"], music=c.get("music", ""), importance=importance(c.get("importance", 1)))
        unit.update(required=bool(c.get("required")), check_status=c.get("check_status"))
        if "measurement" in c:
            unit["measurement"] = c["measurement"]
        units.append(unit)
    return duration, units


def timing_level(error_ms):
    for level in ("none", "minor", "clear"):
        if abs(error_ms) <= RUBRIC["hard_cues"]["bands"][level]["max_abs_ms"]:
            return level
    return "severe"


def selected_rule(row, choices, category):
    code = row.get("rule")
    if not isinstance(code, str) or code not in choices:
        raise ValueError(f"{category}: choose a rule from {', '.join(choices)}")
    rule = choices[code]
    for field in ("level", "points"):
        if field not in row:
            continue
        expected = rule.get(field)
        if field not in rule or type(row[field]) is not type(expected) or row[field] != expected:
            raise ValueError(f"{category}: {field} conflicts with rule {code}")
    return rule


def observation(unit, row, duration, rubric):
    measured = unit.get("measurement")
    if measured:
        if row is not None:
            raise ValueError("A measured cue already has evidence in the export")
        row = dict(**measured, music=f"指定音头 {measured['heard']:.3f}s",
                   picture=f"{measured['action']} 在 {measured['seen']:.3f}s", reason=measured["method"])
    if row is None:
        return None
    words(row, "music", "picture", "reason")
    result = {k: row[k] for k in ("music", "picture", "reason")}
    if unit.get("kind") in ("hard", "cut"):
        if rubric and any(k in row for k in ("rule", "points", "level")):
            raise ValueError("A hard cue is graded from heard/seen or a confirmed miss")
        heard = seconds(row["heard"], duration, "heard")
        if abs(heard-unit["target"]) > .25:
            raise ValueError("The observed attack must match the specified musical cue")
        result.update(at=heard, heard=heard)
        if row.get("missed") is True:
            if row.get("seen") is not None:
                raise ValueError("A missed cue cannot also have an observed action time")
            missed = RUBRIC["hard_cues"]["missed"]
            level = missed["level"]
            result.update(rule=missed["rule"], basis=missed["basis"])
        else:
            seen = seconds(row["seen"], duration, "seen")
            delta = 1000*(Fraction(str(seen))-Fraction(str(heard)))
            level = timing_level(delta)
            band = RUBRIC["hard_cues"]["bands"][level]
            result.update(seen=seen, error_ms=float(delta), rule=band["rule"])
            result["basis"] = f"指定音头与画面相差 {float(delta):+.1f} 毫秒。{band['basis']}"
            if measured and level != "none":
                direction = "提前" if delta > 0 else "延后"
                row.update(fix=f"将动作到位帧或切镜{direction}约 {abs(float(delta)):.0f} 毫秒，再复测。")
    else:
        result["at"] = seconds(row["at"], duration, "at")
        if not unit["start"] <= result["at"] < unit["end"]:
            raise ValueError(f"Evidence must fall inside {unit['id']}")
        if rubric:
            rule = selected_rule(row, rubric["reviews"][unit["category"]], unit["id"])
            level = rule["level"]
            result.update(rule=row["rule"], basis=rule["basis"])
            if unit.get("needs_follow_up") and not row.get("follow_up"):
                return None
            if "follow_up" in rule or "follow_up" in row:
                later = row.get("follow_up")
                if not isinstance(later, dict):
                    raise ValueError(f"{unit['id']}/{row['rule']} needs follow_up: {rule.get('follow_up', '')}")
                words(later, "music", "picture")
                if unit.get("needs_follow_up") and all(
                        fact_text(row[k]) == fact_text(later[k]) for k in ("music", "picture")):
                    raise ValueError("Describe the musical or visual development between observations")
                later_at = seconds(later.get("at"), duration, "follow_up at")
                if not result["at"] < later_at < unit["end"]:
                    raise ValueError(f"follow_up must be later in the same phrase for {unit['id']}")
                result["follow_up"] = dict(at=later_at, music=later["music"], picture=later["picture"])
        else:
            level = row["level"]
        if level not in LOSS:
            raise ValueError(f"Unknown impact level {level!r}")
    if level != "none":
        if measured:
            result["issue"] = unit["id"]
        else:
            words(row, "issue")
            result["issue"] = row["issue"].strip()
        words(row, "fix")
        result["fix"] = row["fix"]
    result.setdefault("basis", IMPACT[level])
    return dict(**result, level=level, source="measured" if measured else "viewed")


def whole_points(quotas, total):
    """Apportion an integer total by largest remainder, breaking ties in sheet order."""
    points = {key: math.floor(quota) for key, quota in quotas.items()}
    extra = total-sum(points.values())
    if extra:
        order = sorted(quotas, key=lambda key: quotas[key]-points[key], reverse=True)
        for key in order[:extra]:
            points[key] += 1
    return points


def score_report(targets, records, pending, awards):
    units = targets["units"]
    v5 = targets.get("version", 3) >= 5
    budget = BUDGET_V5 if v5 else BUDGET
    totals = {cat: sum(u["importance"] for u in units if u["category"] == cat) for cat in BUDGET}
    if min(totals.values()) <= 0 or len({u["id"] for u in units}) != len(units):
        raise ValueError("Score targets need unique IDs and coverage of all four base categories")
    by_id = {r["id"]: r for r in records}
    shares = {cat: {} for cat in BUDGET}
    denominators = totals.copy()
    # Version 2 used its sheet's actual cue weights. Keep that contract when
    # projecting a locked decision onto the integer ledger.
    if targets.get("version") != 2:
        denominators["timing"] = TIMING_REFERENCE_TOTAL
    missing_categories = set()
    for u in units:
        cat, key = u["category"], u["id"]
        entry = by_id.get(key)
        if entry is None:
            missing_categories.add(cat)
            continue
        weight = Fraction(budget[cat])*u["importance"]/denominators[cat]
        entry["unit_max"] = math.ceil(weight)
        entry["weight_denominator"] = denominators[cat]
        entry["impact_percent"] = int(100*LOSS[entry["level"]])
        loss = weight*LOSS[entry["level"]]
        shares[cat][key] = min(1, loss) if entry["level"] == "minor" else loss

    timing_sum = sum(shares["timing"].values())
    timing_capped = timing_sum > budget["timing"]
    if timing_capped:
        # Scale each row before rounding so its ledger reconciles with the cap.
        scale = budget["timing"]/timing_sum
        shares["timing"] = {key: loss*scale for key, loss in shares["timing"].items()}
    exact = {cat: sum(rows.values()) for cat, rows in shares.items()}
    # Round the combined deduction once so tiny errors do not each cost a point.
    total_loss = math.ceil(sum(exact.values()))
    losses = whole_points(exact, total_loss)
    for cat, rows in shares.items():
        for key, points in whole_points(rows, losses[cat]).items():
            by_id[key]["points"] = -points
    base = int(sum(budget.values()))-total_loss
    earned = whole_points({k: budget[k]-v for k, v in exact.items()}, base)
    category_scores = {k: None if k in missing_categories else v for k, v in earned.items()}
    known_bonus = sum(r["points"] for r in awards.values())
    ceiling = base+known_bonus+5*(len(BONUS)-len(awards))
    score = None if pending else base+known_bonus
    status = "pending_evidence" if pending else "passed"
    blockers = [m if isinstance(m, dict) else dict(at=0, reason=m, fix="修复成片音画后重新导出并评分。")
                for m in targets["blockers"]]
    if v5:
        blockers.extend(timing_reasons(units, records))
    if ceiling < PASS_MARK or blockers:
        status = "rework_required"
    reasons = blockers + sorted((r for r in records if r["points"] < 0), key=lambda r: r["points"])
    decision = {"passed": "完整评分已达到 60 分。",
                "pending_evidence": "还有成片证据待 Muse 核实。",
                "rework_required": "请按下列有时间码的原因返工。"}[status]
    if ceiling < PASS_MARK:
        decision = f"{'最高可能得分' if pending else '总分'}低于 60 分，打回重做。"
    report_version = max(3, targets.get("version", 3))
    report = dict(version=report_version, video_sha256=targets["video_sha256"], status=status, threshold=PASS_MARK,
                decision_reason=decision, category_scores=category_scores,
                score=score, display_score=str(score) if score is not None else None,
                maximum_possible=ceiling, base=base if not missing_categories else None,
                confirmed_deductions=losses, timing_cap_applied=timing_capped, highlights=awards,
                assessments=records, pending=pending, rework_reasons=reasons if status == "rework_required" else [],
                next_action={"passed":"deliver", "pending_evidence":"inspect_export",
                             "rework_required":"revise_edit_and_rescore"}[status])
    if v5:
        publishable = status == "passed" and score >= PUBLISH_MARK
        report.update(production_score=score, production_limit=MAX_PRODUCTION, audience_score=None,
                      total_score=None, publish_recommended=publishable, blockers=blockers)
        if blockers:
            report["decision_reason"] = blockers[0]["reason"]
        elif status == "passed":
            report["next_action"] = "suggest_publication" if publishable else "send_for_user_review"
            report["decision_reason"] = "建议用户确认发布。" if publishable else "交给用户审片，按反馈复剪。"
    return report


def fact_text(value):
    return " ".join(value.casefold().split())


def highlight(category, row, targets, rubric):
    duration = targets["duration"]
    if not isinstance(row, dict):
        raise ValueError(f"{category} must be a highlight object or null")
    if rubric:
        rule = selected_rule(row, rubric["highlights"][category], category)
        roles = rule["moments"]
        moments = row.get("moments", [])
        if not isinstance(moments, list) or len(moments) != len(roles):
            raise ValueError(f"{category}/{row['rule']} expects {len(roles)} moments: {', '.join(roles)}")
        entry = dict(category=category, rule=row["rule"], points=rule["points"], basis=rule["basis"])
        if not roles:
            return entry
        words(row, "reason")
        observed = []
        for role, moment in zip(roles, moments):
            words(moment, "music", "picture")
            at = seconds(moment.get("at"), duration, "highlight at")
            if at >= duration or (observed and at <= observed[-1]["at"]):
                raise ValueError("Highlight moments must be distinct and in playback order inside the export")
            observed.append(dict(role=role, at=at, music=moment["music"], picture=moment["picture"]))
        if len(roles) > 1 and len({(fact_text(m["music"]), fact_text(m["picture"])) for m in observed}) == 1:
            raise ValueError("Describe how the music or picture develops between highlight moments")
        if entry["points"] == 3 and not any(
            u["category"] == "emotion" and u["start"] <= observed[0]["at"] and observed[-1]["at"] < u["end"]
            for u in targets["units"]
        ):
            raise ValueError("A phrase-level highlight needs both moments in the same music phrase")
        entry.update(moments=observed, reason=row["reason"],
                     **{k: observed[-1][k] for k in ("at", "music", "picture")})
        return entry

    pts = row["points"]
    if type(pts) is not int or not 0 <= pts <= 5:
        raise ValueError(f"{category} expects integer points from 0 to 5")
    entry = dict(category=category, points=pts, basis=AWARD[pts])
    if pts:
        words(row, "music", "picture", "reason")
        entry.update(at=seconds(row["at"], duration, "highlight at"),
                     **{k: row[k] for k in ("music", "picture", "reason")})
    return entry


def evaluate(targets, evidence):
    units, duration = targets["units"], targets["duration"]
    reviews, highlights = evidence["reviews"], evidence["highlights"]
    rubric = None
    if targets.get("version", 3) >= 4:
        if targets.get("rubric") != RUBRIC:
            raise ValueError("The target sheet must contain the scoring rubric for its version")
        rubric = RUBRIC
    if not isinstance(reviews, dict) or set(reviews)-{u["id"] for u in units}:
        raise ValueError("Unknown review unit")
    if not isinstance(highlights, dict) or set(highlights)-set(BONUS):
        raise ValueError("Unknown highlight category")
    records, pending, issue_ids = [], [], set()
    for u in units:
        cat, key = u["category"], u["id"]
        entry = observation(u, reviews.get(key), duration, rubric)
        if entry is None:
            pending.append(dict(id=key, start=u["start"], end=u["end"], target=u.get("target"),
                                prompt=u.get("prompt"), check_status=u.get("check_status")))
            continue
        if entry["level"] != "none":
            if entry["issue"] in issue_ids:
                raise ValueError(f"Count issue {entry['issue']!r} once under its primary category")
            issue_ids.add(entry["issue"])
        records.append(dict(id=key, category=cat, start=u["start"], end=u["end"],
                            importance=u["importance"], **entry))

    awards, reasons, observed_sets = {}, set(), []
    for cat in BONUS:
        row = highlights.get(cat)
        if row is None:
            pending.append(dict(id=cat, start=0, end=duration))
            continue
        entry = highlight(cat, row, targets, rubric)
        if entry["points"]:
            key = fact_text(entry["reason"])
            if key in reasons:
                raise ValueError("Each highlight needs a distinct additional contribution")
            reasons.add(key)
            if rubric:
                facts = {(m["at"], fact_text(m["music"]), fact_text(m["picture"])) for m in entry["moments"]}
                if any(facts <= other or other <= facts for other in observed_sets):
                    raise ValueError("Each highlight needs distinct musical or editorial evidence")
                observed_sets.append(facts)
        awards[cat] = entry

    return score_report(targets, records, pending, awards)


def start_score(video, job, plan=None, *, inspection=None, expected_sha=None):
    video = video.resolve()
    fingerprint = expected_sha or digest(video)
    if inspection is None:
        source_plan = plan if plan and plan.get("version") == 1 and plan.get("fps") and plan.get("segments") else None
        inspection = inspect_export(video, source_plan, include_cuts=False)
    issues = technical_reasons(inspection)
    if any(m.startswith("The export does not match the plan") for m in inspection["issues"]):
        plan = None
    duration, units = make_targets(video, plan, inspection["events"], issues, inspection["mood_notes"])
    if digest(video) != fingerprint:
        raise ValueError("The export changed while it was being measured. Check the new export.")
    targets = dict(version=VERSION, video=video.name if video.parent == job.resolve() else str(video),
                   video_sha256=fingerprint, duration=duration, units=units, blockers=issues, rubric=RUBRIC)
    target_path = job/"score-targets.json"
    save(target_path, targets)
    evidence = dict(video_sha256=targets["video_sha256"], targets_sha256=digest(target_path),
                    reviews={u["id"]: None for u in units if "measurement" not in u},
                    highlights={k: None for k in BONUS})
    save(job/"score-evidence.json", evidence)
    result, replayed = decide(targets, target_path, evidence["targets_sha256"],
                              lambda: evaluate(targets, evidence), initial=True)
    if replayed:
        result["replayed"] = True
    save(job/"score-report.json", result)
    return result


def finish_score(target_path, evidence_path, job):
    targets, evidence = read(target_path), read(evidence_path)
    video = target_path.parent / targets["video"]
    if (targets["version"] not in (2, 3, 4, VERSION) or digest(target_path) != evidence["targets_sha256"] or
            digest(video) != targets["video_sha256"] or evidence["video_sha256"] != targets["video_sha256"]):
        raise ValueError("Score evidence must match the exact exported video and target sheet")
    if targets["version"] == VERSION:
        result, replayed = decide(targets, target_path, evidence["targets_sha256"],
                                  lambda: evaluate(targets, evidence))
    else:
        result, replayed = legacy_decision(targets, target_path, evidence)
        if result["status"] == "passed":
            raise ValueError("Run check on this legacy export for a v5 delivery decision")
    return write_decision(result, replayed, targets, target_path, video, job)


def legacy_decision(targets, target_path, evidence):
    # Read old ledgers with their original sheet identities and weights.
    with closing(sqlite3.connect(target_path.parent/"score-state.sqlite")) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS decisions (sheet TEXT PRIMARY KEY, report TEXT NOT NULL)")
        lookup = "SELECT report FROM decisions WHERE sheet=?"
        key = evidence["targets_sha256"]
        saved = db.execute(lookup, (key,)).fetchone()
        inserted = False
        if not saved:
            result = evaluate(targets, evidence)
            result.update(targets_sha256=key, targets=str(target_path.resolve()))
            if result["status"] != "pending_evidence":
                inserted = db.execute("INSERT OR IGNORE INTO decisions VALUES (?, ?)",
                                      (key, json.dumps(result, ensure_ascii=False))).rowcount == 1
            saved = db.execute(lookup, (key,)).fetchone()
        replayed = bool(saved) and not inserted
        if saved:
            result = json.loads(saved[0])
            if result["version"] == 2:
                # Replay the locked observations, never the submitter's new grades.
                result.update(score_report(targets, result["assessments"], result["pending"], result["highlights"]))
                db.execute("UPDATE decisions SET report=? WHERE sheet=?",
                           (json.dumps(result, ensure_ascii=False), result["targets_sha256"]))
    return result, replayed


def write_decision(result, replayed, targets, target_path, video, job):
    result["replayed"] = replayed
    if result["status"] == "passed":
        copy = job/"approved.writing"
        shutil.copyfile(video, copy)
        if digest(copy) != targets["video_sha256"]:
            raise ValueError("The video changed during release. Score the new export.")
        copy.replace(job/"mashup.mp4")
        result["file"] = "mashup.mp4"
    save(job/"score-report.json", result)
    if result["status"] != "pending_evidence":
        source_report = dict(result, decision_report=str((job/"score-report.json").resolve()))
        if result["status"] == "passed":
            source_report["file"] = str((job/"mashup.mp4").resolve())
        save(target_path.parent/"score-report.json", source_report)
    limit = result.get("production_limit", 100)
    score_label = (f"{result['score']}/{limit}" if result["score"] is not None
                   else f"最高可能 {result['maximum_possible']}/{limit}")
    if replayed:
        print("Locked decision replayed: the recorded decision is returned; "
              "the submitted evidence was not evaluated. Re-export to score a new cut.")
    print(f"{result['status']} | {score_label} | {result['decision_reason']} | {job/'score-report.json'}")
    for r in result["rework_reasons"]:
        print(f"  {r['at']:.3f}s | {r['reason']} | {r['fix']}")
    return {"passed":0, "rework_required":2, "pending_evidence":3}[result["status"]]
