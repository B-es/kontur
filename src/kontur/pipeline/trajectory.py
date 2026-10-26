"""Student trajectory metrics (S5, chapter 2 section 2.6).

Acts are maximal runs of the same role/event type/artifact with a gap of at
most 30 minutes on the same branch.  The module then computes role-change
intensity ``I``, role entropy ``H`` and the regularity indicator ``R``.
"""

from __future__ import annotations

import csv
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from ..domain.normative import project_work
from ..domain.ocel import OcelEvent, OcelLog

ROLE_LABELS = {
    "r1": "executor",
    "r2": "independent_developer",
    "r3": "reviewer",
    "r4": "responder",
}
ROLE_PRIORITY = {"r3": 4, "r2": 3, "r4": 2, "r1": 1}
_REVIEW_TYPES = {"review_submit", "review_approve", "review_request_changes"}
_RESPONDER_TYPES = {"comment", "revision_response"}
_EVENT_ROLE_HINT = {
    "review_submit": "r3",
    "review_approve": "r3",
    "review_request_changes": "r3",
    "comment": "r4",
    "revision_response": "r4",
    "resubmission": "r4",
    "pr_merge": "r1",
    "pr_open": "r1",
    "pr_update": "r1",
    "commit": "r1",
    "artifact_edit": "r1",
    "ci_run": "r1",
    "issue_open": "r1",
    "issue_close": "r1",
}


def _parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _event_attribute(event: OcelEvent, name: str) -> str:
    for attr in event.attributes:
        if attr.name == name:
            return str(attr.value)
    return ""


def _artifact_id(event: OcelEvent, work_id: str) -> str:
    for link in event.links:
        if link.qualifier in {"changes", "artifact", "relates_to_artifact"}:
            return link.object_id
    return work_id


def role_for_event(event: OcelEvent) -> str:
    explicit = _event_attribute(event, "actor_role") or _event_attribute(event, "role")
    if explicit in ROLE_LABELS:
        return explicit
    for link in event.links:
        if link.qualifier == "reviewer":
            return "r3"
        if link.qualifier == "responder":
            return "r4"
        if link.qualifier == "initiator":
            return "r1"
    return _EVENT_ROLE_HINT.get(event.type, "r1")


@dataclass(frozen=True, slots=True)
class Act:
    role: str
    event_type: str
    artifact_id: str
    start: str
    end: str
    event_ids: tuple[str, ...]
    branch: str = ""

    @property
    def role_label(self) -> str:
        return ROLE_LABELS.get(self.role, self.role)

    def to_dict(self) -> dict[str, object]:
        return {
            "role": self.role,
            "role_label": self.role_label,
            "event_type": self.event_type,
            "artifact_id": self.artifact_id,
            "start": self.start,
            "end": self.end,
            "event_ids": list(self.event_ids),
            "branch": self.branch,
        }


@dataclass(frozen=True, slots=True)
class TrajectoryMetrics:
    work_id: str
    acts: tuple[Act, ...]
    rle: tuple[Act, ...]
    intensity: float | None
    role_entropy: float | None
    regularity: float | None
    phi_first: float | None
    phi_last: float | None
    bins: int
    notes: tuple[str, ...] = ()

    @property
    def act_count(self) -> int:
        return len(self.acts)

    @property
    def role_counts(self) -> dict[str, int]:
        counts = {role: 0 for role in ROLE_LABELS}
        for act in self.acts:
            counts[act.role] = counts.get(act.role, 0) + 1
        return counts

    def to_dict(self) -> dict[str, object]:
        return {
            "work_id": self.work_id,
            "act_count": self.act_count,
            "role_counts": self.role_counts,
            "intensity": self.intensity,
            "role_entropy": self.role_entropy,
            "regularity": self.regularity,
            "phi_first": self.phi_first,
            "phi_last": self.phi_last,
            "bins": self.bins,
            "notes": list(self.notes),
            "acts": [act.to_dict() for act in self.acts],
            "rle": [act.to_dict() for act in self.rle],
        }


def build_acts(events: tuple[OcelEvent, ...], work_id: str, *, gap_minutes: int = 30) -> tuple[Act, ...]:
    ordered = sorted(events, key=lambda event: (_parse_time(event.time), event.id))
    gap_seconds = gap_minutes * 60
    acts: list[Act] = []
    current: dict[str, object] | None = None
    for event in ordered:
        timestamp = _parse_time(event.time)
        role = role_for_event(event)
        artifact = _artifact_id(event, work_id)
        branch = _event_attribute(event, "branch")
        if current is not None:
            same = (
                current["role"] == role
                and current["event_type"] == event.type
                and current["artifact_id"] == artifact
                and current["branch"] == branch
                and (timestamp - current["end_dt"]).total_seconds() <= gap_seconds
            )
            if same:
                current["end_dt"] = timestamp
                current["end"] = event.time
                current["event_ids"].append(event.id)
                continue
            acts.append(
                Act(
                    role=str(current["role"]),
                    event_type=str(current["event_type"]),
                    artifact_id=str(current["artifact_id"]),
                    start=str(current["start"]),
                    end=str(current["end"]),
                    event_ids=tuple(current["event_ids"]),
                    branch=str(current["branch"]),
                )
            )
        current = {
            "role": role,
            "event_type": event.type,
            "artifact_id": artifact,
            "start": event.time,
            "end": event.time,
            "end_dt": timestamp,
            "event_ids": [event.id],
            "branch": branch,
        }
    if current is not None:
        acts.append(
            Act(
                role=str(current["role"]),
                event_type=str(current["event_type"]),
                artifact_id=str(current["artifact_id"]),
                start=str(current["start"]),
                end=str(current["end"]),
                event_ids=tuple(current["event_ids"]),
                branch=str(current["branch"]),
            )
        )
    return tuple(acts)


def rle_acts(acts: tuple[Act, ...]) -> tuple[Act, ...]:
    result: list[Act] = []
    for act in acts:
        if result and result[-1].role == act.role and result[-1].event_type == act.event_type:
            previous = result[-1]
            result[-1] = Act(
                role=previous.role,
                event_type=previous.event_type,
                artifact_id=previous.artifact_id,
                start=previous.start,
                end=act.end,
                event_ids=previous.event_ids + act.event_ids,
                branch=previous.branch,
            )
        else:
            result.append(act)
    return tuple(result)


def _phi(acts: tuple[Act, ...]) -> float:
    if not acts:
        return 0.0
    return sum(1 for act in acts if act.role in {"r2", "r3"}) / len(acts)


def _entropy(counts: dict[str, int]) -> float:
    total = sum(counts.values())
    if total == 0:
        return 0.0
    return -sum((count / total) * math.log(count / total, 3) for count in counts.values() if count)


def trajectory_for_work(log: OcelLog, work_id: str, *, gap_minutes: int = 30) -> TrajectoryMetrics:
    events = project_work(log, work_id)
    acts = build_acts(events, work_id, gap_minutes=gap_minutes)
    rle = rle_acts(acts)
    notes: list[str] = []
    if len(acts) < 3:
        notes.append("fewer than 3 acts: metrics are not reported")
    first = rle[: max(1, len(rle) // 3)] if rle else ()
    last = rle[-max(1, len(rle) // 3) :] if rle else ()
    phi_first = _phi(first) if len(acts) >= 3 else None
    phi_last = _phi(last) if len(acts) >= 3 else None
    intensity = (phi_last - phi_first) if phi_first is not None and phi_last is not None else None

    counts = {role: 0 for role in ROLE_LABELS}
    for act in acts:
        counts[act.role] = counts.get(act.role, 0) + 1
    role_entropy = _entropy(counts) if len(acts) >= 3 else None

    bins = 0
    regularity = None
    if acts:
        days = [_parse_time(act.start).date() for act in acts]
        first_day, last_day = min(days), max(days)
        bins = (last_day - first_day).days + 1
        if bins >= 2 and len(acts) >= 3:
            daily = {day: 0 for day in set(days)}
            for day in days:
                daily[day] += 1
            total = sum(daily.values())
            entropy_bins = -sum(
                (count / total) * math.log(count / total, 2) for count in daily.values() if count
            ) / math.log(bins, 2)
            regularity = max(0.0, min(1.0, 1.0 - entropy_bins))
        else:
            notes.append("regularity needs at least 2 day bins")
    return TrajectoryMetrics(
        work_id=work_id,
        acts=acts,
        rle=rle,
        intensity=intensity,
        role_entropy=role_entropy,
        regularity=regularity,
        phi_first=phi_first,
        phi_last=phi_last,
        bins=bins,
        notes=tuple(notes),
    )


def trajectory_log(log: OcelLog) -> tuple[TrajectoryMetrics, ...]:
    work_ids = sorted(obj.id for obj in log.objects.values() if obj.type == "work")
    return tuple(trajectory_for_work(log, work_id) for work_id in work_ids)


def write_trajectory_csv(metrics: tuple[TrajectoryMetrics, ...], path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter=";")
        writer.writerow(["work_id", "act_count", "intensity", "role_entropy", "regularity", "bins"])
        for item in metrics:
            writer.writerow([item.work_id, item.act_count, item.intensity, item.role_entropy, item.regularity, item.bins])
