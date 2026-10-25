"""Domain ontology: ten object types and twenty-two event types.

The ontology is data, not code.  It lives in ``kontur/data/ontology.json`` so
that it can be reviewed, diffed, and later replaced by a versioned normative
model without touching the extraction pipeline.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources
from typing import Iterable

from .ocel import AttributeSpec


@dataclass(frozen=True, slots=True)
class LinkSpec:
    qualifier: str
    object_types: frozenset[str]
    min: int
    max: int | None


@dataclass(frozen=True, slots=True)
class Ontology:
    version: str
    source: str
    object_types: dict[str, tuple[AttributeSpec, ...]]
    event_types: dict[str, tuple[AttributeSpec, ...]]
    links: dict[str, tuple[LinkSpec, ...]]

    def object_attribute_names(self, type_name: str) -> tuple[str, ...]:
        return tuple(name for name, _ in self.object_types[type_name])

    def event_attribute_names(self, type_name: str) -> tuple[str, ...]:
        return tuple(name for name, _ in self.event_types[type_name])

    def link_specs(self, event_type: str) -> tuple[LinkSpec, ...]:
        return self.links.get(event_type, ())

    def validate_object_type(self, type_name: str) -> bool:
        return type_name in self.object_types

    def validate_event_type(self, type_name: str) -> bool:
        return type_name in self.event_types

    def validate_attribute(self, type_name: str, attribute_name: str, is_event: bool) -> bool:
        specs = self.event_types[type_name] if is_event else self.object_types[type_name]
        return any(name == attribute_name for name, _ in specs)

    def link_spec(self, event_type: str, qualifier: str) -> LinkSpec | None:
        for spec in self.link_specs(event_type):
            if spec.qualifier == qualifier:
                return spec
        return None


def _parse_types(raw: Iterable[dict]) -> dict[str, tuple[AttributeSpec, ...]]:
    result: dict[str, tuple[AttributeSpec, ...]] = {}
    for type_def in raw:
        name = str(type_def["name"])
        if name in result:
            raise ValueError(f"duplicate type in ontology: {name}")
        result[name] = tuple(
            (str(attr["name"]), str(attr["type"]))
            for attr in type_def.get("attributes", [])
        )
    return result


@lru_cache(maxsize=1)
def load_ontology() -> Ontology:
    raw_text = resources.files("kontur.data").joinpath("ontology.json").read_text(encoding="utf-8")
    data = json.loads(raw_text)

    object_types = _parse_types(data.get("objectTypes", []))
    event_types = _parse_types(data.get("eventTypes", []))

    links: dict[str, tuple[LinkSpec, ...]] = {}
    for type_def in data.get("eventTypes", []):
        name = str(type_def["name"])
        specs: list[LinkSpec] = []
        seen: set[str] = set()
        for link in type_def.get("links", []):
            qualifier = str(link["qualifier"])
            if qualifier in seen:
                raise ValueError(f"duplicate qualifier {qualifier!r} on event {name!r}")
            seen.add(qualifier)
            max_value = link.get("max")
            specs.append(
                LinkSpec(
                    qualifier=qualifier,
                    object_types=frozenset(str(t) for t in link.get("object_types", [])),
                    min=int(link.get("min", 0)),
                    max=None if max_value is None else int(max_value),
                )
            )
        links[name] = tuple(specs)

    return Ontology(
        version=str(data.get("version", "0.0.0")),
        source=str(data.get("source", "")),
        object_types=object_types,
        event_types=event_types,
        links=links,
    )
