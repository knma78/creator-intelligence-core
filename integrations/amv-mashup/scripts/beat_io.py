"""Storage for isolated AMV jobs and export-bound reports."""
import hashlib
import json
import os
from pathlib import Path
import tempfile


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def save(path, value):
    text = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)+"\n"
    stream = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         suffix=".writing", delete=False)
    tmp = Path(stream.name)
    try:
        with stream:
            stream.write(text)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def job_dir(root):
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    job = Path(tempfile.mkdtemp(prefix="beat-", dir=root))
    (job/".amv-beat-run").touch()
    print(f"Job: {job}", flush=True)
    return job
