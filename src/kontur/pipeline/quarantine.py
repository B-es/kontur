"""Quarantine unknown event types instead of dropping them (FR-2.1)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from ..domain.ocel import OcelEvent, OcelLog
from ..domain.ontology import Ontology, load_ontology


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class QuarantineResult:
    log: OcelLog
    removed: tuple[OcelEvent, ...]


def quarantine_unknown_events(
    log: OcelLog,
    *,
    ontology: Ontology | None = None,
    path: str | Path | None = None,
) -> QuarantineResult:
    """Remove events whose type is not in the ontology and write them to JSONL."""
    ontology = ontology or load_ontology()
    known = set(ontology.event_types)
    removed = tuple(event for event in log.sorted_events() if event.type not in known)
    if not removed:
        return QuarantineResult(log=log, removed=())

    kept = tuple(event for event in log.sorted_events() if event.type in known)
    filtered = OcelLog(
        object_types=log.object_types,
        event_types=log.event_types,
        objects=dict(log.objects),
        events={event.id: event for event in kept},
        object_links=log.object_links,
    )
    if path is not None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8", newline="\n") as handle:
            for event in removed:
                handle.write(
                    json.dumps(
                        {
                            "at": _now(),
                            "reason": "unknown event type",
                            "event": event.to_dict(),
                        },
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                    + "\n"
                )
    return QuarantineResult(log=filtered, removed=removed)
