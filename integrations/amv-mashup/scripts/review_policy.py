"""Release policy for v5. Production is final before audience feedback."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3

from beat_io import digest, read, save


BUDGET_V5 = {"emotion": 32, "timing": 28, "pacing": 12, "stability": 8}
PUBLISH_MARK = 80
MAX_PRODUCTION = 90
CLEAR_ERROR_MS = 90
MIN_REPEAT = 3


def technical_reasons(inspection):
    reasons = []
    for message in inspection["issues"]:
        at, fix = 0, "修复成片音画后重新导出并检查。"
        if message.startswith("Picture ends at "):
            sound_end = inspection["audio_start"] + inspection["audio_duration"]
            at = max(0, min(inspection["duration"], sound_end))
            fix = "重新核对配乐结尾与末帧，按完整乐句调整尾段并重新导出。"
        elif message.startswith("The export does not match"):
            fix = "按锁定计划的帧数和帧率重新导出，复核所有硬落点。"
        reasons.append(dict(at=at, reason=message, fix=fix))
    return reasons


def timing_reasons(units, records):
    """Repeated, confirmed offsets only. An unclear onset is pending evidence."""
    hard = [u for u in units if u.get("kind") in ("hard", "cut")]
    required = [u for u in hard if u.get("required")]
    if len(required) >= MIN_REPEAT and len(required) < len(hard):
        blockers = repeated_errors(required, records)
        if blockers:
            return blockers
    return repeated_errors(hard, records)


def repeated_errors(focus, records):
    selected = {u["id"] for u in focus}
    rows = [r for r in records if r["id"] in selected]
    early = [r for r in rows if r.get("error_ms", 0) < -CLEAR_ERROR_MS]
    late = [r for r in rows if r.get("error_ms", 0) > CLEAR_ERROR_MS]
    missed = [r for r in rows if r["level"] == "severe" and "error_ms" not in r]
    for label, group in (("画面提前超过 90 毫秒", early), ("画面延后超过 90 毫秒", late),
                         ("确认漏接", missed)):
        if len(group) >= MIN_REPEAT and 2 * len(group) >= len(focus):
            return [dict(at=min(r["at"] for r in group), cue_ids=[r["id"] for r in group],
                         reason=f"{len(focus)} 个核验点中有 {len(group)} 个{label}。",
                         fix="先核对整条音轨的起点，再逐一复查对应动作与重音，重新导出。")]
    return []


def decision_file():
    # Independent of the --out or source-video path. Set one stable location
    # per project on a shared VM. No project footage is stored in the ledger.
    root = Path(os.environ.get("AMV_REVIEW_DIR") or Path.home()/".amv-mashup")
    root = root.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root/"score-state.sqlite"


def rejection_key(targets):
    return f"rejected:{targets['version']}:{targets['video_sha256']}"


def decide(targets, target_path, sheet_sha, compute, *, initial=False):
    """Rejections survive fresh check jobs. Approvals apply to one exact sheet."""
    reject = rejection_key(targets)
    approved = f"approved:{targets['version']}:{sheet_sha}"
    with closing(sqlite3.connect(decision_file(), timeout=15)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS decisions (key TEXT PRIMARY KEY, report TEXT NOT NULL)")
        keys = (reject,) if initial else (reject, approved)
        for key in keys:
            saved = db.execute("SELECT report FROM decisions WHERE key=?", (key,)).fetchone()
            if saved:
                return json.loads(saved[0]), True
        result = compute()
        result.update(targets_sha256=sheet_sha, targets=str(target_path.resolve()))
        if result["status"] != "pending_evidence":
            key = reject if result["status"] == "rework_required" else approved
            db.execute("INSERT INTO decisions VALUES (?, ?)", (key, json.dumps(result, ensure_ascii=False)))
        return result, False


def record_audience(report_path, points, reason, job):
    """Accept an explicit, post-publication user rating. Never alter production."""
    report = read(report_path)
    if (report.get("version") != 5 or report.get("status") != "passed"
            or not report.get("file") or type(report.get("production_score")) is not int):
        raise ValueError("Supply the passing v5 production report for the published file")
    if type(points) is not int or not 0 <= points <= 10 or not reason.strip():
        raise ValueError("Audience points must be an integer from 0 to 10 with a reason")
    video = report_path.parent/report["file"]
    if digest(video) != report["video_sha256"]:
        raise ValueError("Audience evidence must refer to the exact released file")
    with closing(sqlite3.connect(decision_file())) as db:
        if db.execute("SELECT 1 FROM decisions WHERE key=?", (rejection_key(report),)).fetchone():
            raise ValueError("This cut is marked for revision")
        key = f"approved:5:{report['targets_sha256']}"
        saved = db.execute("SELECT report FROM decisions WHERE key=?", (key,)).fetchone()
        if not saved:
            raise ValueError("No recorded approval in this project")
        approved = json.loads(saved[0])
    base = approved["production_score"]
    if base != report["production_score"] or approved["video_sha256"] != report["video_sha256"]:
        raise ValueError("The production decision has changed")
    total = base + points
    outcome = dict(version=5, video_sha256=approved["video_sha256"], production_score=base,
                   audience_score=points, reason=reason.strip(), total_score=total,
                   exceptional_release=base < PUBLISH_MARK, excellent=total >= 90,
                   production_report_sha256=digest(report_path))
    save(job/"audience-report.json", outcome)
    print(f"{base} + {points} = {total}/100 | {job/'audience-report.json'}")
    return 0
