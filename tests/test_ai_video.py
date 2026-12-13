from __future__ import annotations
import json
import os
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from config import Settings
from infrastructure.cancellation import JobCancelledError
from production.ai_settings import VideoAIConfigStore
from production.ai_video import generate_ai_draft, validate_ai_draft
from production.script_video import preview_script_video_plan
from webapp.server import AppState, _run_job, create_handler

DRAFT = {"title": "科学史测试", "scenes": [
    {"narration": "为什么同一个规律能解释地面与天空的运动？", "visual_goal": "展示问题", "keywords": ["地球"]},
    {"narration": "我们先区分观察到的现象与用来解释现象的模型。", "visual_goal": "对比模型", "keywords": ["模型"]},
], "fact_checks": ["正式制作前需核对历史表述。"]}


def settings_at(root):
    return Settings(base_dir=root, cache_dir=root / "cache", output_dir=root / "output",
                    logs_dir=root / "logs", video_factory_root=root / "factory", llm_api_key=None,
                    llm_base_url=None, llm_model="test-text-model")


class AIConfigTests(unittest.TestCase):
    def test_key_private_blank_preserves_clear_removes(self):
        with tempfile.TemporaryDirectory() as directory:
            store = VideoAIConfigStore(settings_at(Path(directory)))
            values = {"base_url": "http://127.0.0.1:9123/v1", "model": "dummy-model"}
            status = store.save({**values, "api_key": "dummy-private-credential"})
            self.assertTrue(status["configured"])
            self.assertNotIn("dummy-private-credential", json.dumps(status))
            self.assertNotIn("dummy-private-credential", store.path.read_text())
            if os.name == "nt":
                self.assertEqual(VideoAIConfigStore(store.settings).resolve().llm_api_key, "dummy-private-credential")
            store.save(values)
            self.assertEqual(store.resolve().llm_api_key, "dummy-private-credential")
            store.save({**values, "clear_key": True})
            self.assertFalse(store.status()["configured"])

    def test_custom_provider_never_copies_shared_key(self):
        with tempfile.TemporaryDirectory() as directory:
            store = VideoAIConfigStore(replace(settings_at(Path(directory)), llm_api_key="shared-secret"))
            self.assertTrue(store.status()["configured"])
            store.save({"base_url": "https://example.invalid/v1", "model": "custom"})
            self.assertIsNone(store.resolve().llm_api_key)
            with self.assertRaises(ValueError):
                store.save({"base_url": "https://user:password@example.invalid/v1", "model": "custom"})


class AIAuthoringTests(unittest.TestCase):
    def test_streamed_output_and_private_context(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = replace(settings_at(Path(directory)), llm_api_key="private-test-key")
            stream = MagicMock()
            stream.__iter__.return_value = [SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=json.dumps(DRAFT, ensure_ascii=False)))])]
            client = MagicMock()
            client.chat.completions.create.return_value = stream
            with patch("openai.OpenAI", return_value=client):
                result = generate_ai_draft({"brief": "讲解科学发展历程", "target_seconds": 60}, settings)
            self.assertEqual(result["script"], "\n".join(item["narration"] for item in DRAFT["scenes"]))
            self.assertFalse(result["knowledge_shared"])
            self.assertNotIn("private-test-key", json.dumps(client.chat.completions.create.call_args.kwargs["messages"]))
            client.close.assert_called_once()

    def test_error_redaction(self):
        with tempfile.TemporaryDirectory() as directory:
            client = MagicMock()
            client.chat.completions.create.side_effect = RuntimeError("private-test-key appeared upstream")
            with patch("openai.OpenAI", return_value=client), self.assertRaises(RuntimeError) as raised:
                generate_ai_draft({"brief": "讲解科学发展历程"}, replace(settings_at(Path(directory)), llm_api_key="private-test-key"))
            self.assertNotIn("private-test-key", str(raised.exception))

    def test_cancel_while_provider_waits(self):
        release = threading.Event()
        client = MagicMock()
        client.chat.completions.create.side_effect = lambda **kwargs: (release.wait(3), MagicMock())[1]
        try:
            with tempfile.TemporaryDirectory() as directory, patch("openai.OpenAI", return_value=client):
                settings = replace(settings_at(Path(directory)), llm_api_key="dummy")
                started = time.monotonic()
                with self.assertRaises(JobCancelledError):
                    generate_ai_draft({"brief": "讲解科学发展历程"}, settings, cancel_requested=lambda: time.monotonic() - started > .1)
            self.assertLess(time.monotonic() - started, 1.5)
        finally:
            release.set()

    def test_exact_ai_anchors_and_edited_script_rejection(self):
        draft = validate_ai_draft(DRAFT)
        with tempfile.TemporaryDirectory() as directory:
            settings = settings_at(Path(directory))
            plan = preview_script_video_plan(draft["script"], settings=settings, ai_storyboard=draft)
            self.assertEqual("".join(scene["script_excerpt"] for scene in plan["scenes"]), draft["script"])
            self.assertTrue(all(scene["ai_direction"] for scene in plan["scenes"]))
            with self.assertRaisesRegex(ValueError, "锚点"):
                preview_script_video_plan(draft["script"] + "新句子。", settings=settings, ai_storyboard=draft)


class AIWebTests(unittest.TestCase):
    def test_settings_job_and_files_without_key_in_queue(self):
        with tempfile.TemporaryDirectory() as directory:
            state = AppState(settings_at(Path(directory)))
            state.runner.notify = lambda: None
            server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(state))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            def post(path, payload, origin=None):
                headers = {"Content-Type": "application/json"}
                if origin:
                    headers["Origin"] = origin
                req = Request(f"http://127.0.0.1:{server.server_port}/api/production/ai/{path}", data=json.dumps(payload).encode(), headers=headers)
                with urlopen(req, timeout=5) as response:
                    return json.load(response)
            try:
                post("settings", {"base_url": "http://127.0.0.1:9123/v1", "model": "dummy-model", "api_key": "dummy-private-key"})
                with self.assertRaises(HTTPError) as raised:
                    post("settings", {"use_default": True}, "http://other.invalid")
                self.assertEqual(raised.exception.code, 403)
                job = post("generate", {"brief": "制作科学发展史短片", "api_key": "must-not-be-queued", "target_seconds": 60})
                self.assertNotIn("api_key", job["payload"])
                with patch("features.video_production.ai.generate_ai_draft", return_value=validate_ai_draft(DRAFT)):
                    _run_job(state, job["id"])
                finished = state.jobs.get(job["id"])
                self.assertEqual(finished["status"], "done")
                self.assertEqual(len(finished["result"]["files"]), 2)
                self.assertNotIn("dummy-private-key", json.dumps(finished))
                self.assertTrue(Path(finished["result"]["files"][0]["path"]).is_file())
                with patch("features.video_production.ai.generate_ai_draft") as repeated:
                    _run_job(state, job["id"])
                repeated.assert_not_called()
            finally:
                server.shutdown(); server.server_close(); thread.join(timeout=3); state.close()

    def test_ai_directions_reach_existing_render_pipeline(self):
        from features.video_production.ai import build_ai_video_job_handler
        from features.contracts import FeatureJobServices
        with tempfile.TemporaryDirectory() as directory:
            state = AppState(settings_at(Path(directory)))
            payload = {"mode": "ai_video", "source": "test", "render_after": True}
            job = state.jobs.create(payload)
            services = FeatureJobServices(lambda *args: None, lambda label, path: {"label": label, "path": str(path)})
            def render(state, job_id, payload, **kwargs):
                self.assertEqual(payload["ai_storyboard"]["script"], payload["script"])
                state.jobs.update(job_id, status="done", result={"files": [], "qa_status": "passed"})
            try:
                with patch("features.video_production.ai.generate_ai_draft", return_value=validate_ai_draft(DRAFT)), patch("features.video_production.jobs.run_script_video_job", side_effect=render) as called:
                    build_ai_video_job_handler(services)(state, job["id"], payload, lambda: None)
                called.assert_called_once()
                self.assertFalse(called.call_args.kwargs["finalize"])
                self.assertIn("ai_draft", state.jobs.get(job["id"])["result"])
            finally:
                state.close()
