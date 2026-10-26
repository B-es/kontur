"""A small, dependency-free OCEL 2.0 model.

Only the parts needed by the prototype are implemented: object types, event
types, objects, events, and event-to-object links with qualifiers.  The
serialized form follows the OCEL 2.0 JSON convention and is canonicalized so
that two runs over the same input produce byte-identical output.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

AttributeValue = str | int | bool
AttributeSpec = tuple[str, str]


def _require_non_empty(value: str, what: str) -> None:
    if not value:
        raise ValueError(f"{what} must not be empty")


@dataclass(frozen=True, slots=True)
class Attribute:
    name: str
    value: AttributeValue
    time: str | None = None

    def __post_init__(self) -> None:
        _require_non_empty(self.name, "attribute name")
        if isinstance(self.value, float):
            raise TypeError("float attributes are not allowed; store integers or strings")
        if not isinstance(self.value, (str, int, bool)):
            raise TypeError(f"unsupported attribute value: {type(self.value)!r}")

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"name": self.name, "value": self.value}
        if self.time is not None:
            data["time"] = self.time
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Attribute":
        return cls(
            name=str(data["name"]),
            value=data["value"],
            time=data.get("time"),
        )


@dataclass(frozen=True, slots=True)
class EventObjectLink:
    object_id: str
    qualifier: str

    def __post_init__(self) -> None:
        _require_non_empty(self.object_id, "object_id")
        _require_non_empty(self.qualifier, "qualifier")

    def to_dict(self) -> dict[str, str]:
        return {"objectId": self.object_id, "qualifier": self.qualifier}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EventObjectLink":
        return cls(object_id=str(data["objectId"]), qualifier=str(data["qualifier"]))


@dataclass(frozen=True, slots=True)
class OcelObject:
    id: str
    type: str
    attributes: tuple[Attribute, ...] = ()

    def __post_init__(self) -> None:
        _require_non_empty(self.id, "object id")
        _require_non_empty(self.type, "object type")

    def to_dict(self) -> dict[str, Any]:
        attrs = sorted(self.attributes, key=lambda a: (a.name, a.time or ""))
        return {
            "id": self.id,
            "type": self.type,
            "attributes": [a.to_dict() for a in attrs],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "OcelObject":
        return cls(
            id=str(data["id"]),
            type=str(data["type"]),
            attributes=tuple(Attribute.from_dict(a) for a in data.get("attributes", [])),
        )


@dataclass(frozen=True, slots=True)
class OcelEvent:
    id: str
    type: str
    time: str
    attributes: tuple[Attribute, ...] = ()
    links: tuple[EventObjectLink, ...] = ()

    def __post_init__(self) -> None:
        _require_non_empty(self.id, "event id")
        _require_non_empty(self.type, "event type")
        _require_non_empty(self.time, "event time")

    def to_dict(self) -> dict[str, Any]:
        attrs = sorted(self.attributes, key=lambda a: (a.name, a.time or ""))
        links = sorted(self.links, key=lambda link: (link.qualifier, link.object_id))
        return {
            "id": self.id,
            "type": self.type,
            "time": self.time,
            "attributes": [a.to_dict() for a in attrs],
            "relationships": [link.to_dict() for link in links],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "OcelEvent":
        return cls(
            id=str(data["id"]),
            type=str(data["type"]),
            time=str(data["time"]),
            attributes=tuple(Attribute.from_dict(a) for a in data.get("attributes", [])),
            links=tuple(
                EventObjectLink.from_dict(link) for link in data.get("relationships", [])
            ),
        )


@dataclass(frozen=True, slots=True)
class ObjectObjectLink:
    source_id: str
    target_id: str
    qualifier: str

    def __post_init__(self) -> None:
        _require_non_empty(self.source_id, "source_id")
        _require_non_empty(self.target_id, "target_id")
        _require_non_empty(self.qualifier, "qualifier")

    def to_dict(self) -> dict[str, str]:
        return {
            "sourceId": self.source_id,
            "targetId": self.target_id,
            "qualifier": self.qualifier,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ObjectObjectLink":
        return cls(
            source_id=str(data["sourceId"]),
            target_id=str(data["targetId"]),
            qualifier=str(data["qualifier"]),
        )


@dataclass
class OcelLog:
    object_types: dict[str, tuple[AttributeSpec, ...]]
    event_types: dict[str, tuple[AttributeSpec, ...]]
    objects: dict[str, OcelObject] = field(default_factory=dict)
    events: dict[str, OcelEvent] = field(default_factory=dict)
    object_links: tuple[ObjectObjectLink, ...] = ()

    def add_object(self, obj: OcelObject) -> None:
        if obj.id in self.objects:
            raise ValueError(f"duplicate object id: {obj.id}")
        self.objects[obj.id] = obj

    def add_event(self, event: OcelEvent) -> None:
        if event.id in self.events:
            raise ValueError(f"duplicate event id: {event.id}")
        self.events[event.id] = event

    def add_object_link(self, link: ObjectObjectLink) -> None:
        if link.source_id not in self.objects or link.target_id not in self.objects:
            raise ValueError("object-object link references an unknown object")
        if link not in self.object_links:
            self.object_links = tuple(sorted(self.object_links + (link,), key=lambda item: (item.source_id, item.target_id, item.qualifier)))

    def sorted_object_links(self) -> Iterator[ObjectObjectLink]:
        for link in sorted(self.object_links, key=lambda item: (item.source_id, item.target_id, item.qualifier)):
            yield link

    def sorted_objects(self) -> Iterator[OcelObject]:
        for object_id in sorted(self.objects):
            yield self.objects[object_id]

    def sorted_events(self) -> Iterator[OcelEvent]:
        for event_id in sorted(self.events):
            yield self.events[event_id]

    def to_dict(self) -> dict[str, Any]:
        object_types = [
            {
                "name": name,
                "attributes": [
                    {"name": attr_name, "type": attr_type}
                    for attr_name, attr_type in sorted(specs)
                ],
            }
            for name, specs in sorted(self.object_types.items())
        ]
        event_types = [
            {
                "name": name,
                "attributes": [
                    {"name": attr_name, "type": attr_type}
                    for attr_name, attr_type in sorted(specs)
                ],
            }
            for name, specs in sorted(self.event_types.items())
        ]
        data: dict[str, Any] = {
            "objectTypes": object_types,
            "eventTypes": event_types,
            "objects": [obj.to_dict() for obj in self.sorted_objects()],
            "events": [event.to_dict() for event in self.sorted_events()],
        }
        links = [link.to_dict() for link in self.sorted_object_links()]
        if links:
            data["objectRelationships"] = links
        return data

    def to_json(self) -> str:
        return (
            json.dumps(
                self.to_dict(),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            + "\n"
        )

    def write(self, path: str | Path) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(self.to_json())

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "OcelLog":
        object_types: dict[str, tuple[AttributeSpec, ...]] = {}
        for type_def in data.get("objectTypes", []):
            name = str(type_def["name"])
            object_types[name] = tuple(
                (str(attr["name"]), str(attr["type"]))
                for attr in type_def.get("attributes", [])
            )
        event_types: dict[str, tuple[AttributeSpec, ...]] = {}
        for type_def in data.get("eventTypes", []):
            name = str(type_def["name"])
            event_types[name] = tuple(
                (str(attr["name"]), str(attr["type"]))
                for attr in type_def.get("attributes", [])
            )
        log = cls(object_types=object_types, event_types=event_types)
        for obj_data in data.get("objects", []):
            log.add_object(OcelObject.from_dict(obj_data))
        for event_data in data.get("events", []):
            log.add_event(OcelEvent.from_dict(event_data))
        for link_data in data.get("objectRelationships", []):
            link = ObjectObjectLink.from_dict(link_data)
            if link.source_id in log.objects and link.target_id in log.objects:
                log.add_object_link(link)
        return log

    @classmethod
    def read(cls, path: str | Path) -> "OcelLog":
        with Path(path).open("r", encoding="utf-8") as handle:
            return cls.from_dict(json.load(handle))
