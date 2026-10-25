"""SQLite persistence for an OCEL log.

SQLite is the operational store for the prototype.  The canonical JSON file is
the interchange and reproducibility artifact; byte-identical export is required
for the JSON, not for the database file.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from ..domain.ocel import Attribute, EventObjectLink, OcelEvent, OcelLog, OcelObject

_SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS objects (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS object_attributes (
    object_id TEXT NOT NULL REFERENCES objects(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    time TEXT,
    time_key TEXT NOT NULL,
    value TEXT NOT NULL,
    value_type TEXT NOT NULL,
    PRIMARY KEY (object_id, name, time_key)
);

CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    time TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS event_attributes (
    event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    time TEXT,
    time_key TEXT NOT NULL,
    value TEXT NOT NULL,
    value_type TEXT NOT NULL,
    PRIMARY KEY (event_id, name, time_key)
);

CREATE TABLE IF NOT EXISTS event_object (
    event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    object_id TEXT NOT NULL REFERENCES objects(id) ON DELETE CASCADE,
    qualifier TEXT NOT NULL,
    PRIMARY KEY (event_id, object_id, qualifier)
);

CREATE INDEX IF NOT EXISTS idx_object_attributes_object
    ON object_attributes(object_id);
CREATE INDEX IF NOT EXISTS idx_event_attributes_event
    ON event_attributes(event_id);
CREATE INDEX IF NOT EXISTS idx_event_object_event
    ON event_object(event_id);
CREATE INDEX IF NOT EXISTS idx_event_object_object
    ON event_object(object_id);
"""


def _encode_value(value: Any) -> tuple[str, str]:
    if isinstance(value, bool):
        return ("true" if value else "false", "bool")
    if isinstance(value, int):
        return (str(value), "int")
    if isinstance(value, str):
        return (value, "string")
    raise TypeError(f"unsupported attribute value: {type(value)!r}")


def _decode_value(value: str, value_type: str) -> Any:
    if value_type == "bool":
        return value == "true"
    if value_type == "int":
        return int(value)
    return value


def _type_defs_to_json(type_defs: dict[str, tuple[tuple[str, str], ...]]) -> str:
    data = {
        name: [{"name": attr_name, "type": attr_type} for attr_name, attr_type in specs]
        for name, specs in type_defs.items()
    }
    return json.dumps(data, ensure_ascii=False, sort_keys=True)


def _type_defs_from_json(raw: str) -> dict[str, tuple[tuple[str, str], ...]]:
    data = json.loads(raw)
    return {
        name: tuple((str(attr["name"]), str(attr["type"])) for attr in attrs)
        for name, attrs in data.items()
    }


class SqliteStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def write(self, log: OcelLog) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as connection:
            connection.executescript(_SCHEMA)
            connection.execute("DELETE FROM event_object")
            connection.execute("DELETE FROM event_attributes")
            connection.execute("DELETE FROM events")
            connection.execute("DELETE FROM object_attributes")
            connection.execute("DELETE FROM objects")
            connection.execute("DELETE FROM meta")

            connection.executemany(
                "INSERT INTO meta(key, value) VALUES (?, ?)",
                [
                    ("schema_version", "1"),
                    (
                        "object_types",
                        _type_defs_to_json(log.object_types),
                    ),
                    (
                        "event_types",
                        _type_defs_to_json(log.event_types),
                    ),
                ],
            )

            for obj in log.sorted_objects():
                connection.execute(
                    "INSERT INTO objects(id, type) VALUES (?, ?)",
                    (obj.id, obj.type),
                )
                for attr in obj.attributes:
                    value, value_type = _encode_value(attr.value)
                    connection.execute(
                        """
                        INSERT INTO object_attributes
                            (object_id, name, time, time_key, value, value_type)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (obj.id, attr.name, attr.time, attr.time or "", value, value_type),
                    )

            for event in log.sorted_events():
                connection.execute(
                    "INSERT INTO events(id, type, time) VALUES (?, ?, ?)",
                    (event.id, event.type, event.time),
                )
                for attr in event.attributes:
                    value, value_type = _encode_value(attr.value)
                    connection.execute(
                        """
                        INSERT INTO event_attributes
                            (event_id, name, time, time_key, value, value_type)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (event.id, attr.name, attr.time, attr.time or "", value, value_type),
                    )
                for link in event.links:
                    connection.execute(
                        """
                        INSERT INTO event_object(event_id, object_id, qualifier)
                        VALUES (?, ?, ?)
                        """,
                        (event.id, link.object_id, link.qualifier),
                    )
            connection.commit()

    def read(self) -> OcelLog:
        if not self.path.exists():
            raise FileNotFoundError(f"SQLite store does not exist: {self.path}")
        with sqlite3.connect(self.path) as connection:
            connection.row_factory = sqlite3.Row
            meta = {
                row["key"]: row["value"] for row in connection.execute("SELECT key, value FROM meta")
            }
            if "object_types" not in meta or "event_types" not in meta:
                raise ValueError("SQLite store is missing the ontology type definitions")
            log = OcelLog(
                object_types=_type_defs_from_json(meta["object_types"]),
                event_types=_type_defs_from_json(meta["event_types"]),
            )

            object_attrs: dict[str, list[Attribute]] = {}
            for row in connection.execute(
                "SELECT object_id, name, time, value, value_type "
                "FROM object_attributes ORDER BY object_id, name, time_key"
            ):
                object_attrs.setdefault(row["object_id"], []).append(
                    Attribute(
                        name=row["name"],
                        value=_decode_value(row["value"], row["value_type"]),
                        time=row["time"],
                    )
                )
            for row in connection.execute("SELECT id, type FROM objects ORDER BY id"):
                log.add_object(
                    OcelObject(
                        id=row["id"],
                        type=row["type"],
                        attributes=tuple(object_attrs.get(row["id"], ())),
                    )
                )

            event_attrs: dict[str, list[Attribute]] = {}
            for row in connection.execute(
                "SELECT event_id, name, time, value, value_type "
                "FROM event_attributes ORDER BY event_id, name, time_key"
            ):
                event_attrs.setdefault(row["event_id"], []).append(
                    Attribute(
                        name=row["name"],
                        value=_decode_value(row["value"], row["value_type"]),
                        time=row["time"],
                    )
                )
            links: dict[str, list[EventObjectLink]] = {}
            for row in connection.execute(
                "SELECT event_id, object_id, qualifier "
                "FROM event_object ORDER BY event_id, qualifier, object_id"
            ):
                links.setdefault(row["event_id"], []).append(
                    EventObjectLink(
                        object_id=row["object_id"],
                        qualifier=row["qualifier"],
                    )
                )
            for row in connection.execute("SELECT id, type, time FROM events ORDER BY id"):
                log.add_event(
                    OcelEvent(
                        id=row["id"],
                        type=row["type"],
                        time=row["time"],
                        attributes=tuple(event_attrs.get(row["id"], ())),
                        links=tuple(links.get(row["id"], ())),
                    )
                )
            return log
