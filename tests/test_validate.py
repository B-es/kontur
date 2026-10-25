from dataclasses import replace
from typing import Iterable

from kontur.domain.ocel import (
    Attribute,
    EventObjectLink,
    OcelEvent,
    OcelLog,
    OcelObject,
)
from kontur.pipeline.validate import count_by_severity, has_errors, validate_log
from tests.helpers import valid_log


def _log_with(
    log: OcelLog,
    objects: Iterable[OcelObject] | None = None,
    events: Iterable[OcelEvent] | None = None,
) -> OcelLog:
    result = OcelLog(object_types=log.object_types, event_types=log.event_types)
    for obj in objects if objects is not None else log.objects.values():
        result.add_object(obj)
    for event in events if events is not None else log.events.values():
        result.add_event(event)
    return result


def _event(log: OcelLog) -> OcelEvent:
    return next(iter(log.events.values()))


def _codes(log: OcelLog) -> set[str]:
    return {issue.code for issue in validate_log(log)}


def test_valid_log_has_no_issues() -> None:
    log = valid_log()
    issues = validate_log(log)
    assert issues == []
    assert not has_errors(issues)
    assert count_by_severity(issues) == {"error": 0, "warning": 0}


def test_missing_mandatory_author_is_an_error() -> None:
    log = valid_log()
    event = _event(log)
    links = tuple(link for link in event.links if link.qualifier != "author")
    broken = _log_with(log, events=[replace(event, links=links)])
    assert "V6" in _codes(broken)


def test_dangling_link_is_an_error() -> None:
    log = valid_log()
    event = _event(log)
    links = tuple(
        EventObjectLink("missing_object", link.qualifier)
        if link.qualifier == "author"
        else link
        for link in event.links
    )
    broken = _log_with(log, events=[replace(event, links=links)])
    assert "V3" in _codes(broken)


def test_unknown_event_type_is_an_error() -> None:
    log = valid_log()
    broken = _log_with(log, events=[replace(_event(log), type="unknown")])
    assert "V2" in _codes(broken)


def test_raw_email_is_a_v9_error() -> None:
    log = valid_log()
    event = _event(log)
    attributes = tuple(
        Attribute("message", "write to student@example.com")
        if attr.name == "message"
        else attr
        for attr in event.attributes
    )
    broken = _log_with(log, events=[replace(event, attributes=attributes)])
    assert "V9" in _codes(broken)


def test_invalid_work_kind_is_an_error() -> None:
    log = valid_log()
    work = next(obj for obj in log.objects.values() if obj.type == "work")
    attributes = tuple(
        Attribute("kind", "unknown") if attr.name == "kind" else attr
        for attr in work.attributes
    )
    objects = [
        replace(work, attributes=attributes) if obj.id == work.id else obj
        for obj in log.objects.values()
    ]
    broken = _log_with(log, objects=objects)
    assert "V8" in _codes(broken)


def test_commit_missing_sha_is_an_error() -> None:
    log = valid_log()
    event = _event(log)
    attributes = tuple(attr for attr in event.attributes if attr.name != "sha")
    broken = _log_with(log, events=[replace(event, attributes=attributes)])
    assert "V8" in _codes(broken)


def test_duplicate_attribute_is_an_error() -> None:
    log = valid_log()
    event = _event(log)
    broken = _log_with(
        log,
        events=[replace(event, attributes=event.attributes + (Attribute("message", "dup"),))],
    )
    assert "V4" in _codes(broken)


def test_unknown_attribute_is_an_error() -> None:
    log = valid_log()
    event = _event(log)
    broken = _log_with(
        log,
        events=[replace(event, attributes=event.attributes + (Attribute("unknown", "x"),))],
    )
    assert "V5" in _codes(broken)


def test_wrong_attribute_type_is_an_error() -> None:
    log = valid_log()
    event = _event(log)
    attributes = tuple(
        Attribute("insertions", "ten") if attr.name == "insertions" else attr
        for attr in event.attributes
    )
    broken = _log_with(log, events=[replace(event, attributes=attributes)])
    assert "V5" in _codes(broken)


def test_author_max_one_is_an_error() -> None:
    log = valid_log()
    event = _event(log)
    author = next(link for link in event.links if link.qualifier == "author")
    broken = _log_with(log, events=[replace(event, links=event.links + (author,))])
    assert "V6" in _codes(broken)
