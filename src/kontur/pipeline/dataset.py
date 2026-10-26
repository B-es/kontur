"""Dataset versioning: immutable OCEL snapshots with checksums and manifests."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..domain.ocel import OcelLog


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True, slots=True)
class DatasetManifest:
    id: str
    created_at: str
    ocel_path: str
    ocel_sha256: str
    event_count: int
    object_count: int
    source: str = ""
    version: str = "1"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "version": self.version,
            "created_at": self.created_at,
            "source": self.source,
            "ocel": {"path": self.ocel_path, "sha256": self.ocel_sha256},
            "event_count": self.event_count,
            "object_count": self.object_count,
        }


def write_dataset(
    log: OcelLog,
    out_dir: str | Path,
    *,
    dataset_id: str | None = None,
    source: str = "",
) -> DatasetManifest:
    """Write a canonical OCEL snapshot and its manifest; return the manifest."""
    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    ocel_path = target / "ocel.json"
    log.write(ocel_path)
    manifest = DatasetManifest(
        id=dataset_id or target.name,
        created_at=_utc_now(),
        ocel_path="ocel.json",
        ocel_sha256=sha256_file(ocel_path),
        event_count=len(log.events),
        object_count=len(log.objects),
        source=source,
    )
    (target / "manifest.json").write_text(
        json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return manifest


def read_manifest(path: str | Path) -> dict[str, Any]:
    manifest_path = Path(path)
    if manifest_path.is_dir():
        manifest_path = manifest_path / "manifest.json"
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def verify_dataset(path: str | Path) -> dict[str, Any]:
    """Verify the OCEL checksum recorded in the dataset manifest."""
    root = Path(path)
    manifest = read_manifest(root)
    ocel_path = root / str(manifest["ocel"]["path"])
    if not ocel_path.exists():
        raise FileNotFoundError(f"dataset OCEL file not found: {ocel_path}")
    actual = sha256_file(ocel_path)
    expected = str(manifest["ocel"]["sha256"])
    return {
        "ok": actual == expected,
        "expected": expected,
        "actual": actual,
        "path": str(ocel_path),
    }
