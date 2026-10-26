"""Backup and restore a Kontur project directory (S8)."""

from __future__ import annotations

import hashlib
import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_INCLUDE = (".kontur", "documents")


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def create_backup(root: str | Path, out: str | Path, *, include: tuple[str, ...] = DEFAULT_INCLUDE) -> dict:
    root = Path(root)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    entries: list[dict[str, str]] = []
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in include:
            base = root / name
            if not base.exists():
                continue
            paths = [base] if base.is_file() else sorted(base.rglob("*"))
            for path in paths:
                if not path.is_file():
                    continue
                relative = path.relative_to(root).as_posix()
                archive.write(path, relative)
                entries.append({"path": relative, "sha256": _sha256(path)})
        manifest = {"created_at": _now(), "root": str(root), "entries": entries}
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    return {"backup": str(out), "files": len(entries), "manifest": manifest}


def verify_backup(path: str | Path) -> dict:
    path = Path(path)
    with zipfile.ZipFile(path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        mismatched = []
        for entry in manifest.get("entries", []):
            name = entry["path"]
            data = archive.read(name)
            actual = hashlib.sha256(data).hexdigest()
            if actual != entry["sha256"]:
                mismatched.append({"path": name, "expected": entry["sha256"], "actual": actual})
    return {"ok": not mismatched, "mismatched": mismatched, "files": len(manifest.get("entries", []))}
