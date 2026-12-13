"""Real local HTTP -> dedicated queue -> yt-dlp -> selected folder, without a B站 account."""
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from config import SETTINGS, Settings
from webapp.bilibili_downloads import API
from webapp.server import AppState, _run_job, create_handler

BV = "BV1234567890"


@contextmanager
def serve(handler):
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join(4)


@contextmanager
def local_video(media: bytes, media_id=BV, *, separate_audio: bytes | None = None):
    from yt_dlp.extractor.bilibili import BiliBiliIE

    class Fixture(BaseHTTPRequestHandler):
        def do_GET(self):
            audio = self.path == "/audio.m4a"
            body = separate_audio if audio else media
            self.send_response(200)
            self.send_header("Content-Type", "audio/mp4" if audio else "video/mp4")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    # Substitute only the remote site's metadata. yt-dlp still selects a
    # format, fetches the bytes over HTTP, finalizes and reports the real file.
    with serve(Fixture) as origin:
        formats = [{
            "format_id": "fixture", "url": origin + "/clip.mp4", "ext": "mp4",
            "height": 720, "vcodec": "h264", "acodec": "aac" if separate_audio is None else "none",
        }]
        if separate_audio is not None:
            formats.append({"format_id": "audio", "url": origin + "/audio.m4a", "ext": "m4a",
                            "vcodec": "none", "acodec": "aac"})
        with patch.object(BiliBiliIE, "_real_extract", return_value={
            "id": media_id, "title": "离线下载验收", "formats": formats,
        }):
            yield


@contextmanager
def workspace(root: Path):
    settings = Settings(base_dir=root, output_dir=root / "output", cache_dir=root / "cache", logs_dir=root / "logs")
    with patch.dict(os.environ, {"JOB_DB_PATH": str(root / "cache/jobs/research.sqlite3"),
                                 "CREATOR_PROGRESS_DB_PATH": str(root / "state/creators.sqlite3"),
                                 "NO_PROXY": "127.0.0.1,localhost"}):
        state = AppState(settings)
        try:
            with serve(create_handler(state)) as address:
                yield state, address
        finally:
            state.close()


def api(address, path, data=None):
    req = Request(address + path,
                  data=None if data is None else json.dumps(data).encode(),
                  headers={"Content-Type": "application/json", "Origin": address})
    with urlopen(req, timeout=10) as response:
        return json.load(response)


def terminal(address, job):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        job = api(address, API + "/" + job["id"])
        if job["status"] not in {"queued", "running"}:
            return job
        time.sleep(0.05)
    raise AssertionError(f"download worker did not finish: {job}")


class DownloadWorkspaceTests(unittest.TestCase):
    def test_portable_skill_download_uses_the_same_isolated_exporter(self):
        import runpy
        from argparse import Namespace

        skill = Path(__file__).resolve().parents[1] / "skills/creator-intelligence/scripts/creator.py"
        execute = runpy.run_path(str(skill))["execute"]
        media = b"offline-skill-media" * 256
        with tempfile.TemporaryDirectory() as directory, local_video(media):
            root = Path(directory)
            dest = root / "素材 目录"
            dest.mkdir()
            settings = Settings(base_dir=root, output_dir=root / "output", cache_dir=root / "cache",
                                logs_dir=root / "logs")
            args = Namespace(command="download", source=BV, directory=str(dest), quality="720", limit=1)
            with (
                patch("processor.whisper.whisper_model_session", side_effect=AssertionError("unexpected ASR")),
                patch("pipeline.run.run_video_pipeline_details", side_effect=AssertionError("unexpected analysis")),
                patch("rag.knowledge_base.build_knowledge_base", side_effect=AssertionError("unexpected index")),
            ):
                first = execute(args, settings, lambda: False)
                second = execute(args, settings, lambda: False)
            expected = dest / (BV + "-720p.mp4")
            self.assertEqual(first["downloaded"], [str(expected)])
            self.assertEqual(second["skipped"], [str(expected)])
            self.assertEqual(expected.read_bytes(), media)
            self.assertFalse(settings.output_dir.exists())
            self.assertFalse(settings.transcript_cache_dir.exists())
            self.assertFalse(settings.knowledge_base_dir.exists())

    def test_compact_status_does_not_probe_optional_workflows(self):
        with tempfile.TemporaryDirectory() as tmp, workspace(Path(tmp)) as (state, address):
            with ExitStack() as stack:
                probes = [stack.enter_context(patch("webapp.server." + name)) for name in (
                    "script_video_runtime_status", "media_runtime_status", "get_openclip_runtime_status",
                    "get_platform_auth_status", "get_douyin_status", "get_system_audio_status",
                )]
                stack.enter_context(patch("webapp.server.importlib.util.find_spec", return_value=None))
                compact = api(address, "/api/health?compact=1")
                self.assertTrue(compact["ok"])
                self.assertIsNone(compact["whisper"])
                flags = compact["features"]
                self.assertTrue(flags["bilibili_download_workspace"])
                self.assertTrue(flags["novel_video"])
                self.assertFalse(flags["advanced_knowledge"])
                self.assertFalse(flags["v3_nlp"])
                for key in ("up_advisor", "creator_discovery", "novel_writing", "native_english_review"):
                    self.assertNotIn(key, flags)
                for probe in probes:
                    probe.assert_not_called()
            self.assertIsNone(state._downloads)
            self.assertEqual(state.jobs.list(), [])

    def test_removed_routes_never_enqueue_or_analyze(self):
        with tempfile.TemporaryDirectory() as tmp, workspace(Path(tmp)) as (state, address):
            for path, body, status in (
                ("/api/skills", None, 404),
                ("/api/creator-discovery", None, 404),
                ("/api/creator-discovery/start-analysis", {}, 404),
                ("/api/up-advisor", {}, 404),
                ("/api/jobs", {"mode": "novel"}, 400),
                ("/api/production/ai/generate", {"brief": "写一段新的原创故事", "content_mode": "novel"}, 400),
            ):
                with self.subTest(path=path), self.assertRaises(HTTPError) as exc:
                    api(address, path, body)
                self.assertEqual(exc.exception.code, status)
            self.assertEqual(state.jobs.list(), [])

    @unittest.skipUnless(shutil.which(SETTINGS.ffmpeg_path), "local FFmpeg required for DASH merge test")
    def test_separate_video_and_audio_merge_directly_in_selected_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dest = root / "选定文件夹"; dest.mkdir()
            ffmpeg = [SETTINGS.ffmpeg_path, "-nostdin", "-hide_banner", "-loglevel", "error"]
            subprocess.run(ffmpeg + ["-f", "lavfi", "-i", "color=s=128x72:r=5", "-f", "lavfi",
                           "-i", "anullsrc=r=22050:cl=mono", "-map", "0:v", "-t", "0.4", "-c:v", "libx264", str(root / "v.mp4"),
                           "-map", "1:a", "-t", "0.4", "-c:a", "aac", str(root / "a.m4a")], check=True, timeout=15)
            with local_video((root / "v.mp4").read_bytes(), separate_audio=(root / "a.m4a").read_bytes()), \
                 workspace(root / "app") as (state, address):
                job = terminal(address, api(address, API, {"source": BV, "directory": str(dest), "quality": "best"}))
                self.assertEqual(job["status"], "done", job.get("error"))
                target = dest / (BV + "-best.mp4")
                self.assertEqual(list(dest.iterdir()), [target])
                self.assertEqual(state.jobs.list(), [])
                subprocess.run(ffmpeg + ["-i", str(target), "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-"],
                               check=True, timeout=10)

    def test_real_transfer_finalizes_in_selected_directory_without_research(self):
        media = b"offline-media-fixture" * 256
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            dest = root / "我的 素材 100%"; dest.mkdir()
            stack.enter_context(local_video(media, BV + "_p2"))
            state, address = stack.enter_context(workspace(root / "app"))
            forbidden = [stack.enter_context(patch(name, side_effect=AssertionError(name))) for name in (
                "webapp.server._run_job", "webapp.server.run_video_pipeline_details",
                "processor.whisper.whisper_model_session", "processor.whisper.transcribe_audio",
                "webapp.server.build_knowledge_base", "webapp.server.get_whisper_runtime_status",
            )]
            request = {"source": "https://www.bilibili.com/video/" + BV + "?p=2", "directory": str(dest),
                       "quality": "720", "limit": 1}
            self.assertEqual(api(address, API)["service"], "bilibili-media-export-v1")
            job = terminal(address, api(address, API, request))
            self.assertEqual(job["status"], "done", job.get("error"))
            expected = dest / (BV + "_p2-720p.mp4")
            self.assertEqual(job["result"]["downloaded"], [str(expected)])
            self.assertEqual(list(dest.iterdir()), [expected])
            self.assertEqual(expected.read_bytes(), media)
            repeat = terminal(address, api(address, API, request))
            self.assertEqual(repeat["result"]["skipped"], [str(expected)])
            self.assertEqual(expected.read_bytes(), media)
            self.assertEqual(state.jobs.list(), [])
            self.assertFalse(state.settings.video_cache_dir.exists())
            self.assertFalse(state.settings.transcript_cache_dir.exists())
            self.assertFalse(state.settings.knowledge_base_dir.exists())
            self.assertFalse(state.settings.output_dir.exists())
            for guard in forbidden:
                guard.assert_not_called()

    def test_missing_or_relative_folder_is_rejected_before_starting(self):
        with tempfile.TemporaryDirectory() as tmp, workspace(Path(tmp)) as (state, address):
            for directory in ("", "relative", str(Path(tmp) / "missing")):
                with self.subTest(directory=directory), self.assertRaises(HTTPError) as error:
                    api(address, API, {"source": BV, "directory": directory})
                self.assertEqual(error.exception.code, 400)
            self.assertEqual(state.downloads.store.list(), [])
            self.assertEqual(state.jobs.list(), [])

    def test_legacy_submission_and_already_queued_request_never_run_analysis(self):
        with tempfile.TemporaryDirectory() as tmp, workspace(Path(tmp)) as (state, address):
            payload = {"source": BV, "mode": "bilibili_download", "download_directory": tmp}
            for mode in ("bilibili_download", "auto"):
                with self.assertRaises(HTTPError) as error:
                    api(address, "/api/jobs", {**payload, "mode": mode})
                self.assertEqual(error.exception.code, 400)
            self.assertEqual(state.jobs.list(), [])
            legacy = state.jobs.create(payload)
            with patch("webapp.server.run_video_pipeline_details") as research:
                _run_job(state, legacy["id"])
                research.assert_not_called()
            self.assertIn("下载已独立", state.jobs.get(legacy["id"])["error"])

    def test_picker_selection_and_dismissal_do_not_create_jobs(self):
        with tempfile.TemporaryDirectory() as tmp, workspace(Path(tmp)) as (state, address):
            with patch("webapp.bilibili_downloads.choose_directory", side_effect=[tmp, ""]):
                self.assertEqual(api(address, API + "/folder", {})["directory"], tmp)
                self.assertEqual(api(address, API + "/folder", {})["directory"], "")
            self.assertEqual(state.jobs.list(), [])
            self.assertIsNone(state._downloads)
