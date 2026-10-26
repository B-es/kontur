"""Participant deletion with anonymized aggregate retention (FR-8.3)."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from ..domain.ocel import EventObjectLink, OcelEvent, OcelLog


@dataclass(frozen=True, slots=True)
class ParticipantDeletionResult:
    log: OcelLog
    participant_id: str
    aggregate: dict[str, object]
    removed_events: int


def _attribute(event: OcelEvent, name: str) -> object | None:
    for attr in event.attributes:
        if attr.name == name:
            return attr.value
    return None


def delete_participant(log: OcelLog, participant_id: str) -> ParticipantDeletionResult:
    participant = log.objects.get(participant_id)
    if participant is None:
        raise KeyError(f"participant not found: {participant_id}")
    if participant.type not in ("student", "team"):
        raise ValueError(f"object is not a participant: {participant.type}")

    linked = [event for event in log.sorted_events() if any(link.object_id == participant_id for link in event.links)]
    times = sorted(event.time for event in linked)
    by_type = Counter(event.type for event in linked)
    aggregate: dict[str, object] = {
        "participant_type": participant.type,
        "event_count": len(linked),
        "first_event": times[0] if times else None,
        "last_event": times[-1] if times else None,
        "events_by_type": dict(sorted(by_type.items())),
        "roles": sorted(
            {
                link.qualifier
                for event in linked
                for link in event.links
                if link.object_id == participant_id
            }
        ),
    }

    events: dict[str, OcelEvent] = {}
    removed = 0
    for event in log.sorted_events():
        links = tuple(link for link in event.links if link.object_id != participant_id)
        if len(links) == len(event.links):
            events[event.id] = event
            continue
        if links:
            events[event.id] = OcelEvent(
                id=event.id,
                type=event.type,
                time=event.time,
                attributes=event.attributes,
                links=links,
            )
        else:
            removed += 1

    objects = {key: obj for key, obj in log.objects.items() if key != participant_id}
    object_links = tuple(
        link
        for link in log.object_links
        if link.source_id != participant_id and link.target_id != participant_id
    )
    filtered = OcelLog(
        object_types=log.object_types,
        event_types=log.event_types,
        objects=objects,
        events=events,
        object_links=object_links,
    )
    return ParticipantDeletionResult(
        log=filtered,
        participant_id=participant_id,
        aggregate=aggregate,
        removed_events=removed,
    )


def write_deletion_report(result: ParticipantDeletionResult, path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(
            {
                "participant_id": result.participant_id,
                "removed_events": result.removed_events,
                "aggregate": result.aggregate,
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
