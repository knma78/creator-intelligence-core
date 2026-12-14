"""Use synthetic declarations only; no news, credentials, downloads or real speech."""
import json
import tempfile
import unittest
from pathlib import Path

from production.briefing_plan import build_timeline, caption_lines, read_brief


class BriefingPlanTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        for name in ("voice.wav", "demo.mp4", "other.mp4"):
            (self.base / name).touch()
        self.story = {
            "topic": "模拟信号", "source": "https://example.org/press", "status": "official", "verified": True,
            "sentences": [{"text": "版本 6.3，新增模拟功能。", "spoken": "版本六点三，新增模拟功能。",
                           "audio": "voice.wav"}],
            "clips": [{"file": "demo.mp4", "kind": "official", "source": "self"}],
        }
        self.data = {"version": 1, "date": "2026-12-14", "items": [self.story]}

    def plan(self, audio=3.5):
        path = self.base / "brief.json"
        path.write_text(json.dumps(self.data), encoding="utf-8")
        brief = read_brief(path, lambda p, kind: audio if kind == "audio" else 720)
        return build_timeline(brief)

    def test_long_edition_timing_no_scene_cap_or_rounding_drift(self):
        self.story["sentences"] *= 120
        plan = self.plan(audio=5.003)
        self.assertEqual(plan["title"], "每周简讯")
        self.assertFalse(plan["gaps"])
        self.assertEqual(len(plan["shots"]), 120)
        self.assertEqual(plan["frames"], 18011)
        self.assertEqual(sum(s["frames"] for s in plan["shots"]), plan["frames"])
        for left, right in zip(plan["shots"], plan["shots"][1:]):
            self.assertEqual(left["start_frame"] + left["frames"], right["start_frame"])
            self.assertAlmostEqual(left["offset"] + left["frames"] / 30, right["offset"])
        self.assertLess(abs(plan["captions"][-1]["end"] - plan["seconds"]), 0.002)

    def test_unverified_story_and_missing_footage(self):
        self.data["edition"] = "daily"
        self.story.pop("verified")
        self.story["clips"][0]["out"] = 1.5
        plan = self.plan()
        self.assertEqual(plan["title"], "每日简讯")
        self.assertEqual(len(plan["blockers"]), 1)
        self.assertEqual(plan["gaps"][0]["missing_seconds"], 2)
        self.assertEqual(plan["gaps"][0]["sentence"], 1)
        self.assertFalse(plan["estimated"])

    def test_local_footage_priority_and_no_borrowing_between_stories(self):
        self.story["clips"][0]["out"] = 2
        self.story["clips"].insert(0, {
            "file": "other.mp4", "source": "self", "kind": "related", "reason": "相同操作演示",
        })
        self.data["items"].append(dict(self.story, topic="另一条新闻", clips=[]))
        plan = self.plan()
        self.assertEqual([(s["kind"], s["frames"]) for s in plan["shots"]],
                         [("official", 60), ("related", 45)])
        self.assertEqual(plan["shots"][-1]["reason"], "相同操作演示")
        self.assertEqual([(g["item"], g["missing_seconds"]) for g in plan["gaps"]], [(2, 3.5)])

    def test_sentence_binding_and_estimated_time(self):
        self.story["sentences"].append({"text": "第二段只配演示画面。"})
        self.story["clips"][0]["sentence"] = 2
        plan = self.plan()
        self.assertTrue(plan["estimated"])
        self.assertEqual(plan["gaps"][0]["sentence"], 1)
        self.assertEqual(plan["shots"][0]["sentence"], 2)

    def test_source_and_footage_validation(self):
        clip = self.story["clips"][0]
        for change in ({"status": "unknown"}, {"source": "未记录"},
                       {"clips": [clip, dict(clip, **{"in": 2})]},
                       {"clips": [dict(clip, kind="partner")]},
                       {"clips": [dict(clip, sentence=0)]}, {"clips": [dict(clip, out=750)]},
                       {"clips": [dict(clip, file="absent.mp4")]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.data["items"] = [{**self.story, **change}]
                self.plan()
        self.data["items"] = [self.story, self.story]
        with self.assertRaisesRegex(ValueError, "重复选题"):
            self.plan()

    def test_caption_split_preserves_numbers_and_versions(self):
        text = "示例中的版本号是GPT-6.3，模拟进度已经达到95.2%，画面只用于字幕测试。"
        lines = caption_lines(text, 8)
        self.assertGreater(len(lines), 1)
        self.assertEqual("".join(lines), text)
        for token in ("GPT-6.3", "95.2%"):
            self.assertTrue(any(token in line for line in lines))
        with self.assertRaises(ValueError):
            caption_lines("a" * 36, 3)
