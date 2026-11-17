"""Export a project's documents, database, logs and configuration as a ZIP."""

from __future__ import annotations

import hashlib
import json
import zipfile
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path

SKIP_PARTS = {"__pycache__", ".pytest_cache", ".git", "node_modules"}


def _iter_files(root: Path):
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(root)
        if any(part in SKIP_PARTS for part in relative.parts):
            continue
        if path.suffix in {".pyc", ".pyo", ".tmp"} or path.name.endswith((".sqlite-wal", ".sqlite-shm")):
            continue
        yield path, relative


def build_project_zip(root: str | Path, *, include_documents: bool = True) -> bytes:
    base = Path(root).resolve()
    files = []
    for path, relative in _iter_files(base):
        top = relative.parts[0] if relative.parts else ""
        if top == "documents" and not include_documents:
            continue
        if top not in {"documents", ".kontur"}:
            continue
        files.append((path, relative))
    manifest = {
        "created_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "root": str(base),
        "files": [
            {
                "path": relative.as_posix(),
                "size": path.stat().st_size,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
            for path, relative in files
        ],
    }
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        for path, relative in files:
            zf.write(path, relative.as_posix())
    return buffer.getvalue()


def export_project(root: str | Path, out: str | Path) -> dict[str, object]:
    data = build_project_zip(root)
    target = Path(out)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return {"archive": str(target), "bytes": len(data)}
