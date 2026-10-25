"""Dataset quality report for one extraction run."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from .extract import ExtractionResult


def build_quality_report(result: ExtractionResult) -> dict[str, Any]:
    log = result.log
    events_by_type = Counter(event.type for event in log.events.values())
    objects_by_type = Counter(obj.type for obj in log.objects.values())
    links = sum(len(event.links) for event in log.events.values())
    return {
        "schema_version": 1,
        "repo": str(result.repo),
        "rev": result.rev,
        "commits_in_git": result.commits_in_git,
        "commits_extracted": result.commits_extracted,
        "completeness": round(result.completeness, 6),
        "objects": len(log.objects),
        "events": len(log.events),
        "links": links,
        "objects_by_type": dict(sorted(objects_by_type.items())),
        "events_by_type": dict(sorted(events_by_type.items())),
        "authors": objects_by_type.get("student", 0),
        "artifacts": objects_by_type.get("artifact", 0),
        "duration_seconds": result.duration_seconds,
        "warnings": list(result.warnings),
    }


def write_quality_report(report: dict[str, Any], path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    with target.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(payload)
