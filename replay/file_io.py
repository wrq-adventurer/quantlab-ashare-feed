"""Single-file writes shared by data imports, the workbench and strategy exports."""
from contextlib import contextmanager
import json
from pathlib import Path
from uuid import uuid4


@contextmanager
def atomic_path(path):
    """Publish only a finished file, with staging on the same filesystem."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        yield staged
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def write_bytes(path, data):
    with atomic_path(path) as staged:
        staged.write_bytes(data)


def write_text(path, text):
    with atomic_path(path) as staged:
        staged.write_text(text, encoding="utf-8")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path, data):
    write_text(path, json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False))
