"""Reference dictionaries derived from an OCEL log (FR-8.2)."""

from __future__ import annotations

import json
from pathlib import Path

from ..domain.ocel import OcelLog, OcelObject


def _attrs(obj: OcelObject) -> dict[str, object]:
    return {attr.name: attr.value for attr in obj.attributes}


def build_dictionaries(log: OcelLog, *, model_ids: tuple[str, ...] = ()) -> dict[str, object]:
    works = []
    students = []
    checkpoints = []
    for obj in log.sorted_objects():
        attrs = _attrs(obj)
        if obj.type == "work":
            works.append(
                {
                    "id": obj.id,
                    "title": attrs.get("title", ""),
                    "kind": attrs.get("kind", ""),
                    "deadline": attrs.get("deadline"),
                }
            )
        elif obj.type == "student":
            students.append(
                {
                    "id": obj.id,
                    "pseudonym": attrs.get("pseudonym", ""),
                }
            )
        elif obj.type == "checkpoint":
            checkpoints.append(
                {
                    "id": obj.id,
                    "title": attrs.get("title", ""),
                    "deadline": attrs.get("deadline"),
                }
            )
    return {
        "works": works,
        "students": students,
        "checkpoints": checkpoints,
        "models": sorted(set(model_ids)),
    }


def write_dictionaries(data: dict[str, object], path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
