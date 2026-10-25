import json

import pytest

from kontur.domain.ocel import (
    Attribute,
    EventObjectLink,
    OcelEvent,
    OcelLog,
    OcelObject,
)

OBJECT_TYPES = {"work": (("title", "string"),)}
EVENT_TYPES = {"commit": (("sha", "string"),)}


def _log(reverse: bool = False) -> OcelLog:
    log = OcelLog(object_types=OBJECT_TYPES, event_types=EVENT_TYPES)
    objects = [
        OcelObject("work_1", "work", (Attribute("title", "Test"),)),
        OcelObject("student_1", "student", (Attribute("pseudonym", "student-1"),)),
    ]
    events = [
        OcelEvent(
            "event_1",
            "commit",
            "2026-01-15T07:00:00Z",
            (Attribute("sha", "a" * 40),),
            (
                EventObjectLink("work_1", "relates_to_work"),
                EventObjectLink("student_1", "author"),
            ),
        ),
        OcelEvent(
            "event_2",
            "commit",
            "2026-01-16T07:00:00Z",
            (Attribute("sha", "b" * 40),),
            (
                EventObjectLink("work_1", "relates_to_work"),
                EventObjectLink("student_1", "author"),
            ),
        ),
    ]
    if reverse:
        objects.reverse()
        events.reverse()
    for obj in objects:
        log.add_object(obj)
    for event in events:
        log.add_event(event)
    return log


def test_float_attributes_are_rejected() -> None:
    with pytest.raises(TypeError):
        Attribute("ratio", 1.5)  # type: ignore[arg-type]


def test_duplicate_ids_are_rejected() -> None:
    log = OcelLog(object_types=OBJECT_TYPES, event_types=EVENT_TYPES)
    obj = OcelObject("work_1", "work")
    log.add_object(obj)
    with pytest.raises(ValueError):
        log.add_object(obj)
    event = OcelEvent("event_1", "commit", "2026-01-15T07:00:00Z")
    log.add_event(event)
    with pytest.raises(ValueError):
        log.add_event(event)


def test_json_is_canonical_and_order_independent() -> None:
    first = _log().to_json()
    second = _log(reverse=True).to_json()
    assert first == second
    assert first.endswith("\n")
    data = json.loads(first)
    assert [event["id"] for event in data["events"]] == ["event_1", "event_2"]
    assert [obj["id"] for obj in data["objects"]] == ["student_1", "work_1"]


def test_roundtrip(tmp_path) -> None:
    path = tmp_path / "ocel.json"
    log = _log()
    log.write(path)
    restored = OcelLog.read(path)
    assert restored.to_dict() == log.to_dict()
    assert restored.to_json() == log.to_json()


def test_attribute_time_is_preserved(tmp_path) -> None:
    path = tmp_path / "ocel.json"
    log = OcelLog(object_types={"work": ()}, event_types={})
    log.add_object(
        OcelObject(
            "work_1",
            "work",
            (Attribute("title", "A", time="2026-01-15T00:00:00Z"),),
        )
    )
    log.write(path)
    restored = OcelLog.read(path)
    attr = restored.objects["work_1"].attributes[0]
    assert attr.time == "2026-01-15T00:00:00Z"
