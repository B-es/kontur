"""Integrity checks for an OCEL log.

The checks are deliberately explicit and numbered after the V1-V9 list in the
thesis.  They are cheap enough to run on every extraction and strict enough to
catch the mistakes that matter for the prototype: dangling links, unknown
types, missing mandatory links, wrong attribute types, and raw e-mail leakage.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable

from ..domain.ocel import Attribute, OcelEvent, OcelLog
from ..domain.ontology import Ontology, load_ontology
from ..domain.pseudonymize import EMAIL_RE, PHONE_RE

_DATETIME_ATTRS = {"author_date", "committer_date"}


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    code: str
    severity: str
    message: str
    subject: str | None = None

    def __str__(self) -> str:
        location = f" [{self.subject}]" if self.subject else ""
        return f"{self.code} {self.severity}{location}: {self.message}"


def _parse_datetime(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed


def _check_attribute_value(attr: Attribute, expected_type: str) -> str | None:
    value = attr.value
    if expected_type == "string":
        return None if isinstance(value, str) else "expected string"
    if expected_type == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            return "expected int"
        return None
    if expected_type == "bool":
        return None if isinstance(value, bool) else "expected bool"
    if expected_type == "datetime":
        if not isinstance(value, str) or _parse_datetime(value) is None:
            return "expected ISO-8601 datetime with timezone"
        return None
    return f"unknown ontology type {expected_type!r}"


def _check_pii(attr: Attribute) -> list[ValidationIssue]:
    if not isinstance(attr.value, str):
        return []
    issues: list[ValidationIssue] = []
    if EMAIL_RE.search(attr.value):
        issues.append(
            ValidationIssue(
                code="V9",
                severity="error",
                message=f"raw e-mail address in attribute {attr.name!r}",
                subject=attr.name,
            )
        )
    elif PHONE_RE.search(attr.value):
        issues.append(
            ValidationIssue(
                code="V9",
                severity="warning",
                message=f"possible phone number in attribute {attr.name!r}",
                subject=attr.name,
            )
        )
    return issues


def _check_attributes(
    attributes: Iterable[Attribute],
    declared: dict[str, str],
    owner: str,
) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    seen: set[tuple[str, str]] = set()
    for attr in attributes:
        key = (attr.name, attr.time or "")
        if key in seen:
            issues.append(
                ValidationIssue(
                    code="V4",
                    severity="error",
                    message=f"duplicate attribute {attr.name!r} at the same time",
                    subject=owner,
                )
            )
        seen.add(key)
        if attr.name not in declared:
            issues.append(
                ValidationIssue(
                    code="V5",
                    severity="error",
                    message=f"attribute {attr.name!r} is not declared in the ontology",
                    subject=owner,
                )
            )
        else:
            problem = _check_attribute_value(attr, declared[attr.name])
            if problem:
                issues.append(
                    ValidationIssue(
                        code="V5",
                        severity="error",
                        message=f"attribute {attr.name!r}: {problem}",
                        subject=owner,
                    )
                )
            if declared[attr.name] == "string":
                issues.extend(_check_pii(attr))
    return issues


def _check_event_links(event: OcelEvent, log: OcelLog, ontology: Ontology) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    counts: dict[str, int] = {}
    for link in event.links:
        counts[link.qualifier] = counts.get(link.qualifier, 0) + 1
        if link.object_id not in log.objects:
            issues.append(
                ValidationIssue(
                    code="V3",
                    severity="error",
                    message=f"dangling link to object {link.object_id!r}",
                    subject=event.id,
                )
            )
            continue
        spec = ontology.link_spec(event.type, link.qualifier)
        if spec is None:
            issues.append(
                ValidationIssue(
                    code="V5",
                    severity="error",
                    message=f"qualifier {link.qualifier!r} is not allowed for {event.type!r}",
                    subject=event.id,
                )
            )
            continue
        if log.objects[link.object_id].type not in spec.object_types:
            issues.append(
                ValidationIssue(
                    code="V5",
                    severity="error",
                    message=(
                        f"qualifier {link.qualifier!r} cannot point to "
                        f"{log.objects[link.object_id].type!r}"
                    ),
                    subject=event.id,
                )
            )

    for spec in ontology.link_specs(event.type):
        count = counts.get(spec.qualifier, 0)
        if count < spec.min:
            issues.append(
                ValidationIssue(
                    code="V6",
                    severity="error",
                    message=(
                        f"qualifier {spec.qualifier!r} has {count} link(s), "
                        f"minimum is {spec.min}"
                    ),
                    subject=event.id,
                )
            )
        if spec.max is not None and count > spec.max:
            issues.append(
                ValidationIssue(
                    code="V6",
                    severity="error",
                    message=(
                        f"qualifier {spec.qualifier!r} has {count} link(s), "
                        f"maximum is {spec.max}"
                    ),
                    subject=event.id,
                )
            )
    return issues


def validate_log(log: OcelLog, ontology: Ontology | None = None) -> list[ValidationIssue]:
    ontology = ontology or load_ontology()
    issues: list[ValidationIssue] = []

    if not log.object_types:
        issues.append(ValidationIssue("V1", "error", "no object types declared"))
    if not log.event_types:
        issues.append(ValidationIssue("V1", "error", "no event types declared"))

    linked_objects: set[str] = set()
    for event in log.sorted_events():
        if event.type not in ontology.event_types:
            issues.append(
                ValidationIssue(
                    code="V2",
                    severity="error",
                    message=f"unknown event type {event.type!r}",
                    subject=event.id,
                )
            )
            continue
        if _parse_datetime(event.time) is None:
            issues.append(
                ValidationIssue(
                    code="V2",
                    severity="error",
                    message=f"invalid event time {event.time!r}",
                    subject=event.id,
                )
            )
        declared = dict(ontology.event_types[event.type])
        issues.extend(_check_attributes(event.attributes, declared, event.id))
        issues.extend(_check_event_links(event, log, ontology))
        linked_objects.update(link.object_id for link in event.links)

    for obj in log.sorted_objects():
        if obj.type not in ontology.object_types:
            issues.append(
                ValidationIssue(
                    code="V2",
                    severity="error",
                    message=f"unknown object type {obj.type!r}",
                    subject=obj.id,
                )
            )
            continue
        declared = dict(ontology.object_types[obj.type])
        issues.extend(_check_attributes(obj.attributes, declared, obj.id))
        if obj.id not in linked_objects:
            issues.append(
                ValidationIssue(
                    code="V7",
                    severity="warning",
                    message="object is not linked to any event",
                    subject=obj.id,
                )
            )
        if obj.type == "work":
            values = {attr.name: attr.value for attr in obj.attributes}
            if values.get("kind") not in ("educational", "research"):
                issues.append(
                    ValidationIssue(
                        code="V8",
                        severity="error",
                        message="work.kind must be 'educational' or 'research'",
                        subject=obj.id,
                    )
                )

    for event in log.sorted_events():
        if event.type != "commit":
            continue
        values = {attr.name: attr.value for attr in event.attributes}
        for required in ("sha", "message", "author_date", "committer_date"):
            if required not in values:
                issues.append(
                    ValidationIssue(
                        code="V8",
                        severity="error",
                        message=f"commit event is missing attribute {required!r}",
                        subject=event.id,
                    )
                )
    return issues


def has_errors(issues: Iterable[ValidationIssue]) -> bool:
    return any(issue.severity == "error" for issue in issues)


def count_by_severity(issues: Iterable[ValidationIssue]) -> dict[str, int]:
    result = {"error": 0, "warning": 0}
    for issue in issues:
        result[issue.severity] = result.get(issue.severity, 0) + 1
    return result
