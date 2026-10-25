"""XES projection used as the single-case baseline for H1.

The projection is intentionally simple: one trace per work, one event per
OCEL event linked to that work, and the student pseudonym as ``org:resource``.
It is not a replacement for the object-centric log; it is the comparison
representation required by the first hypothesis.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable
from xml.sax.saxutils import escape

from ..domain.ocel import Attribute, OcelEvent, OcelLog, OcelObject

_XES_NS = "http://www.xes-standard.org/"


def _attr(value: str) -> str:
    """Quote an XML attribute value deterministically.

    ``xml.sax.saxutils.quoteattr`` may choose single quotes and therefore leave
    embedded double quotes unescaped.  XES consumers expect the regular XML
    entities, and tests assert on ``&quot;``, so always use double quotes and
    escape both quote characters explicitly.
    """
    escaped = escape(value, {'"': "&quot;", "'": "&apos;"})
    return f'"{escaped}"'


def _string(key: str, value: str) -> str:
    return f"<string key={_attr(key)} value={_attr(value)}/>"


def _int(key: str, value: int) -> str:
    return f"<int key={_attr(key)} value={_attr(str(value))}/>"


def _boolean(key: str, value: bool) -> str:
    return f"<boolean key={_attr(key)} value={_attr('true' if value else 'false')}/>"


def _date(key: str, value: str) -> str:
    return f"<date key={_attr(key)} value={_attr(value)}/>"


def _attribute_xml(attr: Attribute) -> str:
    if isinstance(attr.value, bool):
        return _boolean(f"attr.{attr.name}", attr.value)
    if isinstance(attr.value, int):
        return _int(f"attr.{attr.name}", attr.value)
    return _string(f"attr.{attr.name}", str(attr.value))


def _linked_objects(event: OcelEvent, log: OcelLog, qualifiers: Iterable[str]) -> list[OcelObject]:
    allowed = set(qualifiers)
    result: list[OcelObject] = []
    for link in event.links:
        if link.qualifier in allowed and link.object_id in log.objects:
            result.append(log.objects[link.object_id])
    return result


def _author_resource(event: OcelEvent, log: OcelLog) -> str:
    objects = _linked_objects(event, log, ("author", "reviewer", "initiator"))
    if not objects:
        return ""
    obj = objects[0]
    for attr in obj.attributes:
        if attr.name == "pseudonym" and isinstance(attr.value, str):
            return attr.value
    return obj.id


def _artifact_paths(event: OcelEvent, log: OcelLog) -> str:
    objects = _linked_objects(event, log, ("changes", "artifact", "relates_to_artifact"))
    paths: list[str] = []
    for obj in objects:
        for attr in obj.attributes:
            if attr.name == "path" and isinstance(attr.value, str):
                paths.append(attr.value)
                break
        else:
            paths.append(obj.id)
    return ";".join(sorted(set(paths)))


def _work_for_event(event: OcelEvent, log: OcelLog) -> str | None:
    for qualifier in ("relates_to_work", "work"):
        for link in event.links:
            if link.qualifier == qualifier and link.object_id in log.objects:
                obj = log.objects[link.object_id]
                if obj.type == "work":
                    return obj.id
    return None


def _trace_xml(work: OcelObject, events: list[OcelEvent], log: OcelLog) -> list[str]:
    lines = ["  <trace>", f"    {_string('concept:name', work.id)}"]
    for attr in sorted(work.attributes, key=lambda a: a.name):
        if attr.name in ("kind", "title", "deadline"):
            lines.append(f"    {_string(f'work.{attr.name}', str(attr.value))}")
    for event in events:
        lines.append("    <event>")
        lines.append(f"      {_string('concept:name', event.type)}")
        lines.append(f"      {_date('time:timestamp', event.time)}")
        resource = _author_resource(event, log)
        if resource:
            lines.append(f"      {_string('org:resource', resource)}")
        paths = _artifact_paths(event, log)
        if paths:
            lines.append(f"      {_string('artifact:path', paths)}")
        for attr in sorted(event.attributes, key=lambda a: a.name):
            lines.append(f"      {_attribute_xml(attr)}")
        lines.append("    </event>")
    lines.append("  </trace>")
    return lines


def export_xes(log: OcelLog, path: str | Path) -> None:
    works = [obj for obj in log.sorted_objects() if obj.type == "work"]
    events_by_work: dict[str, list[OcelEvent]] = {work.id: [] for work in works}
    for event in log.sorted_events():
        work_id = _work_for_event(event, log)
        if work_id is not None and work_id in events_by_work:
            events_by_work[work_id].append(event)

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<log xes.version="2.0" xmlns="{_XES_NS}">',
        '  <extension name="Concept" prefix="concept" uri="http://www.xes-standard.org/concept.xesext"/>',
        '  <extension name="Time" prefix="time" uri="http://www.xes-standard.org/time.xesext"/>',
        '  <extension name="Organizational" prefix="org" uri="http://www.xes-standard.org/org.xesext"/>',
        '  <global scope="trace">',
        f"    {_string('concept:name', 'work')}",
        "  </global>",
        '  <global scope="event">',
        f"    {_string('concept:name', 'event')}",
        '  </global>',
    ]
    for work in works:
        events = sorted(events_by_work[work.id], key=lambda e: (e.time, e.id))
        lines.extend(_trace_xml(work, events, log))
    lines.append("</log>")
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines) + "\n")
