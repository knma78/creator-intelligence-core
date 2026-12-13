from contextlib import nullcontext
from dataclasses import replace
import pytest

from config import SETTINGS
from production import ffmpeg_renderer


def test_render_failure_preserves_existing_output(tmp_path, monkeypatch):
    source = tmp_path / 'source.mp4'
    output = tmp_path / 'existing.mp4'
    source.write_bytes(b'source')
    output.write_bytes(b'original')
    monkeypatch.setattr(ffmpeg_renderer, 'inspect_ffmpeg_runtime', lambda *a, **k: {'available': True, 'nvenc_validated': False})
    class Manager:
        def lease(self, *args, **kwargs):
            return nullcontext()
    monkeypatch.setattr(ffmpeg_renderer, 'get_resource_manager', lambda *_: Manager())
    monkeypatch.setattr(ffmpeg_renderer, '_run_ffmpeg_cancellable', lambda *a, **k: (1, 'render failed'))
    with pytest.raises(RuntimeError, match='FFmpeg render failed'):
        ffmpeg_renderer.render_master(source, output, settings=replace(SETTINGS, base_dir=tmp_path))
    assert output.read_bytes() == b'original'
