"""Install the portable artifact away from the checkout; no server or network needed."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

from tools.build_creator_skill import archive_bytes


class PortableSkillTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.base = Path(folder.name)
        with ZipFile(io.BytesIO(archive_bytes())) as archive:
            cls.members = archive.namelist()
            archive.extractall(cls.base)
        cls.skill = cls.base / "creator-intelligence"
        cls.entry = cls.skill / "scripts" / "creator.py"

    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=self.base, prefix="测试 工作区")
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name)

    def cli(self, *args, success=True, expected_code=None):
        other = self.base / "do-not-write"
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(self.entry), "--workspace", str(self.work), *map(str, args)],
            cwd=self.base, timeout=30, encoding="utf-8", capture_output=True,
            env={**os.environ, "OUTPUT_DIR": str(other), "CACHE_DIR": str(other),
                 "VIDEO_PRODUCTION_DIR": str(other), "ANALYTICS_DB_PATH": str(other / "analysis.duckdb")},
        )
        if expected_code is None:
            expected_code = 0 if success else 1
        self.assertEqual(result.returncode, expected_code, result.stderr + result.stdout)
        self.assertFalse(other.exists())
        payload = json.loads(result.stdout)
        self.assertEqual(payload["ok"], expected_code == 0)
        return payload["error"] if expected_code == 1 else payload["result"]

    def test_archive_excludes_private_data_and_desktop(self):
        self.assertTrue((self.skill / "SKILL.md").is_file())
        core = self.skill / "scripts/core"
        self.assertTrue((core / "config.py").is_file())
        self.assertTrue((core / "requirements/media.txt").is_file())
        self.assertFalse((core / "webapp").exists())
        prefix = "creator-intelligence/scripts/core/integrations/amv-mashup/"
        expected = {
            "LICENSE", "templates/benchmark-arc.json", "templates/score-rubric-v4.json",
            "scripts/assemble.py", "scripts/beat_io.py", "scripts/beat_check.py",
            "scripts/beat_edit.py", "scripts/beat_media.py", "scripts/beat_plan.py",
            "scripts/beat_score.py", "scripts/render_segments.py", "scripts/review_policy.py",
            "scripts/template_arc.py",
        }
        self.assertEqual({n for n in self.members if "integrations" in Path(n).parts},
                         {prefix + name for name in expected})
        self.assertTrue((self.skill / "references/amv.md").is_file())
        self.assertTrue((self.skill / "references/briefing.md").is_file())
        self.assertTrue((core / "production/briefing.py").is_file())
        self.assertTrue((core / "requirements/amv.txt").is_file())
        for name in self.members:
            self.assertTrue(name.startswith("creator-intelligence/"))
            self.assertFalse(set(Path(name).parts) & {
                "cache", "logs", "output", "state", ".env", "backups", "tests", "..",
            })
            if name.startswith(prefix):
                continue
            if not name.endswith(".py") and not name.endswith("/LICENSE"):
                self.assertIn(Path(name).name, {
                    "SKILL.md", "openai.yaml", "THIRD_PARTY_NOTICES.md", "requirements.txt",
                    "core.txt", "video.txt", "download.txt", "media.txt", "amv.txt", "amv.md", "briefing.md",
                })

    def test_preview_and_bad_download_create_no_analysis_or_render(self):
        script = self.work / "自己的旁白.txt"
        script.write_text("山谷里的雨停了，最后一列火车从隧道里钻了出来。小镇才刚刚醒来。", encoding="utf-8")
        self.assertTrue(self.cli("preview", script)["scenes"])
        self.cli("download", "BV1234567890", "--directory", "not-absolute", success=False)
        self.assertEqual(list(self.work.iterdir()), [script])

    def test_local_research_and_index_are_separate(self):
        source = self.work / "示例.mp4"
        source.write_bytes(b"offline: use the explicit subtitles")
        subtitles = self.work / "示例.srt"
        subtitles.write_text("1\n00:00:00,000 --> 00:00:04,000\n这是一段讲述月球轨道的测试视频。\n",
                             encoding="utf-8")
        result = self.cli("research", source, "--subtitle", subtitles)
        self.assertTrue(Path(result["report"]).is_file())
        self.assertTrue(self.cli("sources")["sources"][0]["subtitle_ready"])
        self.cli("search", "月球轨道", success=False)
        self.assertTrue(Path(self.cli("index")["index"]).is_file())
        matches = self.cli("search", "月球轨道")["matches"]
        self.assertEqual(matches[0]["video_id"], result["video_id"])

    def test_optional_amv_dependency_does_not_block_doctor(self):
        def minimal(*args):
            return subprocess.run(
                [sys.executable, "-I", "-B", "-S", str(self.entry), "--workspace", str(self.work), *args],
                capture_output=True, encoding="utf-8", cwd=self.base, timeout=20,
            )

        status = minimal("doctor")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertFalse(json.loads(status.stdout)["result"]["packages"]["numpy"])
        result = minimal("amv", "scan", "--clips", str(self.work), "--music", "unused.wav")
        self.assertEqual(result.returncode, 1)
        self.assertIn("requirements/amv.txt", json.loads(result.stdout)["error"])
        self.assertFalse((self.work / "output").exists())

    def test_portable_briefing_blocks_unverified_then_renders_local_video(self):
        import shutil
        from unittest.mock import patch

        from config import Settings

        settings = Settings()
        ffmpeg = shutil.which(settings.video_ffmpeg_path)
        ffprobe = shutil.which(settings.ffprobe_path)
        if not ffmpeg or not ffprobe or Path(ffmpeg).stem.lower() != "ffmpeg":
            self.skipTest("Briefing smoke test requires full FFmpeg and FFprobe")
        self.enterContext(patch.dict(os.environ, VIDEO_FFMPEG_PATH=ffmpeg, FFPROBE_PATH=ffprobe))
        subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=24:d=4",
                        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1.2",
                        "-map", "0:v:0", "-threads", "1", "-c:v", "libx264", str(self.work / "画面.mp4"),
                        "-map", "1:a:0", str(self.work / "录音.wav")], check=True, timeout=20)
        path = self.work / "本期.json"
        story = {
            "topic": "模拟演示", "status": "forecast", "source": "https://example.org/demo",
            "sentences": [{"text": "演示预计使用 6.3 版。", "audio": "录音.wav"},
                          {"text": "这是模拟画面。", "audio": "录音.wav"}],
            "clips": [{"file": "画面.mp4", "kind": "official", "source": "self", "out": 2, "sentence": 1},
                      {"file": "画面.mp4", "kind": "related", "source": "self", "in": 2, "sentence": 2,
                       "reason": "旧版操作演示"}],
        }
        data = {"version": 1, "date": "2026-12-15", "items": [story]}
        path.write_text(json.dumps(data), encoding="utf-8")
        for action in ("plan", "render"):
            blocked = self.cli("briefing", action, path, expected_code=2)
            self.assertTrue(blocked["blockers"])
            self.assertEqual(list(blocked["files"]), ["plan"])
        story["verified"] = True
        path.write_text(json.dumps(data), encoding="utf-8")
        plan = self.cli("briefing", "plan", path)
        self.assertTrue(any("共用录音" in warning for warning in plan["warnings"]))
        self.assertFalse(plan["estimated"])
        self.assertEqual(list(plan["files"]), ["plan"])
        self.assertEqual(plan["substitutions"][0]["reason"], "旧版操作演示")
        result = self.cli("briefing", "render", path)
        self.assertNotEqual(plan["job_dir"], result["job_dir"])
        self.assertTrue(result["review_required"])
        self.assertFalse(result["blockers"])
        files = result["files"]
        self.assertTrue(Path(files["video"]).is_file())
        self.assertIn("6.3", Path(files["srt"]).read_text(encoding="utf-8"))
        qa = json.loads(Path(files["qa"]).read_text(encoding="utf-8"))
        self.assertEqual(qa["subtitles"]["max_lines_per_block"], 1)
        self.assertEqual(int(qa["probe"]["streams"][0]["nb_frames"]), 72)
        self.assertEqual(len(qa["frames"]), 2)
        for sample in qa["frames"]:
            self.assertTrue((Path(result["job_dir"]) / sample["file"]).is_file())

    def test_portable_amv_plan_render_and_review_boundary(self):
        import shutil
        import wave
        from unittest.mock import patch

        from config import Settings

        try:
            import numpy as np
        except ImportError:
            self.skipTest("Optional AMV dependency NumPy not installed")
        settings = Settings()
        ffmpeg = shutil.which(settings.video_ffmpeg_path)
        ffprobe = shutil.which(settings.ffprobe_path)
        if not ffmpeg or not ffprobe or Path(ffmpeg).stem.lower() != "ffmpeg":
            self.skipTest("AMV smoke test requires full FFmpeg and FFprobe")
        self.enterContext(patch.dict(os.environ, VIDEO_FFMPEG_PATH=ffmpeg, FFPROBE_PATH=ffprobe))
        clips = self.work / "素材"
        clips.mkdir()
        original = clips / "动作.mp4"
        subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=24:d=10",
                        "-threads", "1", "-c:v", "libx264", "-an", str(original)], check=True, timeout=20)
        rate = 24000
        sound = self.work / "节奏.wav"
        y = 0.04 * np.sin(2 * np.pi * 220 * np.arange(9 * rate) / rate)
        t = np.arange(rate // 8) / rate
        for second in (1, 4, 7.25):
            start = round(second * rate)
            y[start:start + len(t)] += 0.6 * np.cos(2 * np.pi * 850 * t) * np.exp(-55 * t)
        with wave.open(str(sound), "wb") as track:
            track.setparams((1, 2, rate, 0, "NONE", "not compressed"))
            track.writeframes((32767 * y).astype("<i2").tobytes())
        common = ("--clips", clips, "--music", sound, "--width", 320, "--height", 180)
        scan = self.cli("amv", "scan", *common)
        self.assertGreater(scan["attacks"], 0)
        self.assertEqual(set(scan["files"]), {"guide.json"})
        guide = self.work / "镜头.json"
        guide.write_text(json.dumps({
            "shots": [{"src": original.name, "in": a, "out": a + 4, "at": a + 1.5} for a in (0, 5)],
            "phrases": [{"start": a, "end": a + 3, "keep": a != 3, "optional": a == 3} for a in (0, 3, 6)],
            "cues": [{"time": 1}, {"time": 7.25}],
        }), encoding="utf-8")
        plan = self.cli("amv", "plan", *common, "--guide", guide)
        self.assertEqual(plan["frames"], 144)
        self.assertFalse(list(Path(plan["job_dir"]).glob("*.mp4")))
        self.assertIn("job_id", self.cli("amv", "render", "--job", plan["job_dir"], success=False))
        rough = self.cli("amv", "render", "--job", plan["job_id"])
        self.assertNotEqual(rough["job_dir"], plan["job_dir"])
        self.assertTrue(rough["review_required"])
        self.assertEqual(rough["score_status"], "pending_evidence")
        self.assertFalse(rough["blocking_errors"])
        self.assertFalse(rough["delivered"])
        checked = self.cli("amv", "check", "--video", rough["files"]["rough.mp4"], "--job", rough["job_id"])
        self.assertIn("check-report.json", checked["files"])
        self.assertNotIn("rough.mp4", checked["files"])
        pending = self.cli("amv", "score", "--job", rough["job_id"], expected_code=3)
        self.assertFalse(pending["delivered"])
        self.assertFalse(list(self.work.rglob("mashup.mp4")))
        self._verify_scored_delivery(rough)
        self.assertFalse(list(self.work.rglob("analysis.json")))
        self.assertTrue((self.work / "state" / "amv-reviews").exists())
        for action, item, filename in (("render", plan, "edit-list.json"), ("score", rough, "score-targets.json")):
            Path(item["files"][filename]).write_text("{}", encoding="utf-8")
            self.assertIn("变更", self.cli("amv", action, "--job", item["job_id"], success=False))

    def _verify_scored_delivery(self, rough):
        # Synthetic observations are strictly test fixtures for our generated color pattern.
        files = rough["files"]
        evidence = json.loads(Path(files["score-evidence.json"]).read_text(encoding="utf-8"))
        targets = json.loads(Path(files["score-targets.json"]).read_text(encoding="utf-8"))
        categories = {"emotion": "follows_phrase", "pacing": "phrase_readable",
                      "stability": "continuous", "timing": "window_met"}
        for unit in targets["units"]:
            if unit["id"] not in evidence["reviews"]:
                continue
            record = {"music": "synthetic tone", "picture": "test pattern", "reason": "test fixture"}
            if unit.get("kind") in ("hard", "cut"):
                record.update(heard=unit["target"], seen=unit["target"])
            else:
                record.update(at=unit["start"], rule=categories[unit["category"]])
                if unit.get("needs_follow_up"):
                    record["follow_up"] = {"at": unit["end"] - 1 / 24, "music": "pulse tail",
                                           "picture": "moving test pattern"}
            evidence["reviews"][unit["id"]] = record
        evidence["highlights"] = {name: {"rule": "standard"} for name in evidence["highlights"]}
        filled = self.work / "模拟复核.json"
        filled.write_text(json.dumps(evidence), encoding="utf-8")
        result = self.cli("amv", "score", "--job", rough["job_id"], "--evidence", filled)
        self.assertTrue(result["delivered"])
        self.assertEqual(result["score_status"], "passed")
        self.assertEqual(Path(result["files"]["mashup.mp4"]).read_bytes(), Path(files["rough.mp4"]).read_bytes())
        feedback = self.cli("amv", "audience", "--job", result["job_id"], "--points", 5,
                            "--reason", "synthetic feedback fixture")
        self.assertEqual(feedback["total_score"], result["production_score"] + 5)
