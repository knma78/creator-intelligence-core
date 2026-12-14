"""Build a portable, UI-free Skill from the actual imports, never from a repository snapshot."""
from __future__ import annotations

import argparse
import ast
import io
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "creator-intelligence"
ENTRY = SKILL / "scripts" / "creator.py"
PACKAGES = {
    "config", "analyzer", "downloader", "exporter", "features", "infrastructure",
    "intelligence", "models", "pipeline", "processor", "production", "rag",
}
AMV_RESOURCES = (
    "LICENSE", "templates/benchmark-arc.json", "templates/score-rubric-v4.json",
    "scripts/assemble.py", "scripts/beat_check.py", "scripts/beat_edit.py", "scripts/beat_io.py",
    "scripts/beat_media.py", "scripts/beat_plan.py", "scripts/beat_score.py", "scripts/render_segments.py",
    "scripts/review_policy.py", "scripts/template_arc.py",
)
RESOURCES = (
    "LICENSE", "THIRD_PARTY_NOTICES.md", "requirements.txt",
    "requirements/core.txt", "requirements/download.txt", "requirements/media.txt",
    "requirements/video.txt", "requirements/amv.txt",
    *(f"integrations/amv-mashup/{name}" for name in AMV_RESOURCES),
)


def imports(source):
    tree = ast.parse(source.read_text(encoding="utf-8-sig"), filename=str(source))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                yield item.name
        elif isinstance(node, ast.ImportFrom):
            prefix = []
            if node.level:
                prefix = list(source.relative_to(ROOT).parts[:-node.level])
            base = ".".join(prefix + ([node.module] if node.module else []))
            yield base
            for item in node.names:
                yield f"{base}.{item.name}"


def runtime_sources():
    # Follow lazy imports and package initializers too. Never glob the user's checkout.
    pending = [ENTRY]
    seen = {ENTRY}
    while pending:
        for name in imports(pending.pop()):
            parts = name.split(".")
            if parts[0] not in PACKAGES:
                continue
            for depth in range(1, len(parts) + 1):
                stem = ROOT.joinpath(*parts[:depth])
                init = stem / "__init__.py"
                path = init if init.is_file() else stem.with_suffix(".py")
                if path not in seen and path.is_file():
                    if path.resolve() != path:
                        raise ValueError(f"Refusing linked source: {path}")
                    seen.add(path)
                    pending.append(path)
                    yield path


def archive_bytes():
    files = {name: SKILL / name for name in (
        "SKILL.md", "agents/openai.yaml", "scripts/creator.py", "references/amv.md", "references/briefing.md",
    )}
    for source in [*runtime_sources(), *(ROOT / item for item in RESOURCES)]:
        files["scripts/core/" + source.relative_to(ROOT).as_posix()] = source
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, source in sorted(files.items()):
            if source.resolve() != source:
                raise ValueError(f"Refusing linked resource: {name}")
            data = source.read_bytes()
            info = zipfile.ZipInfo(f"{SKILL.name}/{name}")
            archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
    return buffer.getvalue()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist" / "creator-intelligence.zip")
    target = parser.parse_args().output
    data = archive_bytes()
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb") as stream:
        stream.write(data)
    print(f"{target} ({len(data)} bytes)")
