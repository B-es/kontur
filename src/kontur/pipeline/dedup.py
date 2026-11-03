"""Deterministic deduplication by source, identifier and time (FR-2.2)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from ..domain.ocel import OcelEvent, OcelLog


def _source(event: OcelEvent) -> str:
    for attr in event.attributes:
        if attr.name == "source":
            return str(attr.value)
    return ""


def default_key(event: OcelEvent) -> tuple[object, ...]:
    return (
        _source(event),
        event.type,
        event.time,
        tuple(sorted((link.object_id, link.qualifier) for link in event.links)),
        tuple(sorted((attr.name, attr.value) for attr in event.attributes)),
    )


@dataclass(frozen=True, slots=True)
class DedupResult:
    log: OcelLog
    removed: tuple[OcelEvent, ...]


def dedupe_events(
    log: OcelLog,
    *,
    key: Callable[[OcelEvent], tuple[object, ...]] = default_key,
) -> DedupResult:
    seen: set[tuple[object, ...]] = set()
    kept: list[OcelEvent] = []
    removed: list[OcelEvent] = []
    for event in log.sorted_events():
        marker = key(event)
        if marker in seen:
            removed.append(event)
        else:
            seen.add(marker)
            kept.append(event)
    if not removed:
        return DedupResult(log=log, removed=())
    filtered = OcelLog(
        object_types=log.object_types,
        event_types=log.event_types,
        objects=dict(log.objects),
        events={event.id: event for event in kept},
        object_links=log.object_links,
    )
    return DedupResult(log=filtered, removed=tuple(removed))
