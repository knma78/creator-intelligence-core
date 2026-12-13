from __future__ import annotations

import json
import tempfile
import threading
import unittest
import wave
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from http.server import ThreadingHTTPServer

from PIL import Image
from config import Settings
from features.contracts import FeatureJobServices
from features.video_production.jobs import run_script_video_job
from infrastructure.cancellation import JobCancelledError
from production.captions import write_vtt, parse_vtt
from production.novel_video import clean_novel_text, make_novel_background, narration_chunks, synthesize_novel
from production.script_runtime import script_delivery_ready
from production.script_video import preview_script_video_plan
from tests.test_ai_video import settings_at
from webapp.server import AppState, create_handler

STORY = "凌晨两点，林舟收到一封明天寄出的信。信里只有一句话：别开门。\n他没有出声，把手机贴近门缝，打开录音。"


class NovelVideoTests(unittest.TestCase):
    def test_chunks_preserve_entire_story_and_limit_requests(self):
        text = (STORY + "\n")*40
        parts = narration_chunks(text, 800)
        self.assertEqual("".join(parts), text)
        self.assertTrue(all(len(part) <= 800 for part in parts))
        self.assertEqual(clean_novel_text("\ufeff"+STORY.replace("\n", "\r\n")), STORY)

    def test_novel_preview_does_not_read_research_or_change_story(self):
        with tempfile.TemporaryDirectory() as directory, patch("production.script_video.derive_rough_template", side_effect=AssertionError("must not read research")):
            plan = preview_script_video_plan(STORY, title="明日来信", content_mode="novel", settings=settings_at(Path(directory)))
        self.assertEqual(plan["strategy"], "novel_narration")
        self.assertEqual(plan["scenes"][0]["script_excerpt"], STORY)
        self.assertEqual(plan["scenes"][0]["camera_motion"], "2% push-in")
        self.assertFalse(plan["decision_inputs"]["research_covers_used"])

    def test_background_is_deterministic_and_decodeable(self):
        with tempfile.TemporaryDirectory() as directory:
            first = make_novel_background(Path(directory)/"a.png", title="明日来信", width=360, height=640)
            second = make_novel_background(Path(directory)/"b.png", title="明日来信", width=360, height=640)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            with Image.open(first) as image:
                self.assertEqual(image.size, (360, 640)); image.verify()

    def test_mp4_ready_does_not_require_capcut(self):
        status = {"render_available": True, "available": False, "capcut": {"available": False}}
        self.assertTrue(script_delivery_ready(status, "mp4"))
        self.assertFalse(script_delivery_ready(status, "capcut"))
        self.assertFalse(script_delivery_ready({"available": True}, "capcut"))
        self.assertFalse(script_delivery_ready(
            {"available": True, "capcut": {"available": True, "running": True}}, "capcut"
        ))

    def test_segment_cache_merges_monotonic_timeline_and_reuses_audio(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings = settings_at(root)
            calls = []
            def speak(text_path, audio, subtitle, **kwargs):
                calls.append(text_path)
                audio.write_bytes(b"fake-audio"+text_path.read_bytes())
                write_vtt([{"start": 0, "end": 2, "text": text_path.read_text(encoding="utf-8")}], subtitle)
                return "windows-sapi"
            def ffmpeg(command, **kwargs):
                destination = Path(command[-1])
                if destination.suffix == ".wav":
                    with wave.open(str(destination), "wb") as writer:
                        writer.setnchannels(1); writer.setsampwidth(2); writer.setframerate(24000)
                        writer.writeframes(b"\0\0"*48000)
                else:
                    destination.write_bytes(b"combined-audio")
                return 0, "", ""
            text = (STORY+"\n")*20
            audio, subtitle = root/"narration.mp3", root/"narration.vtt"
            with patch("production.script_video._run_cancellable_process", side_effect=ffmpeg), patch("production.script_video._media_duration", return_value=2), patch("production.qa.probe_media", return_value={"format": {"duration": 2}}):
                synthesize_novel(text, audio, subtitle, settings=settings, voice="test", rate="+0%", synthesize=speak)
                count = len(calls)
                synthesize_novel(text, audio, subtitle, settings=settings, voice="test", rate="+0%", synthesize=speak)
            self.assertGreater(count, 1)
            self.assertEqual(len(calls), count)
            cues = parse_vtt(subtitle)
            self.assertTrue(all(a["end"] <= b["start"] for a, b in zip(cues, cues[1:])))
            self.assertEqual("".join(c for cue in cues for c in cue["text"] if not c.isspace()), "".join(c for c in text if not c.isspace()))
            record = json.loads((root/"segments.json").read_text(encoding="utf-8"))
            self.assertEqual(record["duration"], count*2)
            # Cancellation during PCM merge must retain cached chunks, not partial deliverables.
            partial_wav = root/"narration_segments"/"combined.partial.wav"
            with patch("production.script_video._run_cancellable_process", side_effect=ffmpeg), patch("production.script_video._media_duration", return_value=2), patch("production.qa.probe_media", return_value={"format": {"duration": 2}}):
                with self.assertRaises(JobCancelledError):
                    synthesize_novel(text, audio, subtitle, settings=settings, voice="test", rate="+0%",
                                      synthesize=speak, cancel_requested=partial_wav.exists)
            self.assertFalse(partial_wav.exists())
            self.assertFalse((root/".narration.partial.mp3").exists())
            self.assertEqual(len(calls), count)

    def test_cancel_before_audio_work(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaises(JobCancelledError):
                synthesize_novel(STORY, root/"audio.mp3", root/"audio.vtt", settings=settings_at(root),
                                  voice="test", rate="+0%", synthesize=lambda *args: self.fail("should not run"),
                                  cancel_requested=lambda: True)
            self.assertFalse((root/"audio.mp3").exists())

    def test_job_exports_mp4_without_building_capcut(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = AppState(settings_at(root))
            payload = {"mode": "script_video", "content_mode": "novel", "script": STORY}
            job = state.jobs.create(payload)
            paths = {key: root/key for key in ["video", "narration", "srt_subtitle", "script", "storyboard", "qa", "render_record", "segments"]}
            result = {"paths": paths, "qa_status": "passed", "content_mode": "novel"}
            services = FeatureJobServices(lambda *args: None, lambda label, path: {"label": label, "path": str(path)})
            try:
                with patch("features.video_production.jobs.run_script_video_pipeline", return_value=result) as pipeline, patch("features.video_production.jobs._build_capcut_draft") as capcut:
                    run_script_video_job(state, job["id"], payload, services=services)
                capcut.assert_not_called()
                self.assertEqual(pipeline.call_args.kwargs["content_mode"], "novel")
                completed = state.jobs.get(job["id"])
                self.assertEqual(completed["status"], "done")
                self.assertEqual(completed["result"]["export_status"], "mp4_ready")
                self.assertTrue(any("MP4" in item["label"] for item in completed["result"]["files"]))
            finally:
                state.close()

    def test_http_novel_submission_works_without_ai_or_capcut(self):
        with tempfile.TemporaryDirectory() as directory:
            state = AppState(settings_at(Path(directory)))
            state.runner.notify = lambda: None
            server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(state))
            thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
            payload = {"script": STORY, "content_mode": "novel", "output_mode": "mp4"}
            def post(body):
                request = Request(f"http://127.0.0.1:{server.server_port}/api/production/script-render", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
                with urlopen(request, timeout=5) as response:
                    return json.load(response)
            try:
                with patch("webapp.server.script_video_runtime_status", return_value={"render_available": True, "available": False, "capcut": {"available": False}}):
                    job = post(payload)
                    self.assertEqual(job["payload"]["content_mode"], "novel")
                    self.assertEqual(job["payload"]["output_mode"], "mp4")
                    with self.assertRaises(HTTPError) as raised:
                        post({**payload, "output_mode": "capcut"})
                    self.assertEqual(raised.exception.code, 503)
            finally:
                server.shutdown(); server.server_close(); thread.join(timeout=3); state.close()

    def test_retired_writing_does_not_submit_a_job(self):
        with tempfile.TemporaryDirectory() as directory:
            state = AppState(settings_at(Path(directory)))
            try:
                for payload in ({"mode": "novel"}, {"mode": "ai_video", "content_mode": "novel"}):
                    with self.assertRaises(ValueError):
                        state.submit(payload)
                self.assertEqual(state.jobs.list(), [])
            finally:
                state.close()
