"""SQLite persistence for an OCEL log.

SQLite is the operational store for the prototype.  The canonical JSON file is
the interchange and reproducibility artifact; byte-identical export is required
for the JSON, not for the database file.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..domain.ocel import (
    Attribute,
    EventObjectLink,
    ObjectObjectLink,
    OcelEvent,
    OcelLog,
    OcelObject,
)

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

CREATE TABLE IF NOT EXISTS object_object (
    source_id TEXT NOT NULL REFERENCES objects(id) ON DELETE CASCADE,
    target_id TEXT NOT NULL REFERENCES objects(id) ON DELETE CASCADE,
    qualifier TEXT NOT NULL,
    PRIMARY KEY (source_id, target_id, qualifier)
);

CREATE TABLE IF NOT EXISTS datasets (
    id TEXT PRIMARY KEY,
    path TEXT NOT NULL,
    checksum TEXT NOT NULL,
    created_at TEXT NOT NULL,
    event_count INTEGER NOT NULL,
    object_count INTEGER NOT NULL,
    manifest TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS interventions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    work_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    intervention TEXT NOT NULL,
    utility REAL NOT NULL,
    escalation INTEGER NOT NULL,
    reason TEXT NOT NULL,
    rule TEXT NOT NULL DEFAULT '',
    data TEXT NOT NULL DEFAULT '',
    reaction TEXT NOT NULL DEFAULT '',
    reaction_at TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_object_object_source
    ON object_object(source_id);
CREATE INDEX IF NOT EXISTS idx_object_object_target
    ON object_object(target_id);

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


def _ensure_intervention_columns(connection: sqlite3.Connection) -> None:
    existing = {row[1] for row in connection.execute("PRAGMA table_info(interventions)")}
    for name, ddl in (
        ("rule", "TEXT NOT NULL DEFAULT ''"),
        ("data", "TEXT NOT NULL DEFAULT ''"),
        ("reaction", "TEXT NOT NULL DEFAULT ''"),
        ("reaction_at", "TEXT"),
    ):
        if name not in existing:
            connection.execute(f"ALTER TABLE interventions ADD COLUMN {name} {ddl}")


class SqliteStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def write(self, log: OcelLog) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as connection:
            connection.executescript(_SCHEMA)
            connection.execute("DELETE FROM object_object")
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
            for link in log.sorted_object_links():
                connection.execute(
                    "INSERT INTO object_object(source_id, target_id, qualifier) VALUES (?, ?, ?)",
                    (link.source_id, link.target_id, link.qualifier),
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
            for row in connection.execute(
                "SELECT source_id, target_id, qualifier FROM object_object "
                "ORDER BY source_id, target_id, qualifier"
            ):
                if row["source_id"] in log.objects and row["target_id"] in log.objects:
                    log.add_object_link(
                        ObjectObjectLink(
                            source_id=row["source_id"],
                            target_id=row["target_id"],
                            qualifier=row["qualifier"],
                        )
                    )
            return log

    # ------------------------------------------------------------------
    # Query API and dataset registry (S3)
    # ------------------------------------------------------------------

    def query_events(
        self,
        *,
        event_type: str | None = None,
        object_id: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int = 1000,
    ) -> list[OcelEvent]:
        log = self.read()
        result = []
        for event in log.events.values():
            if event_type and event.type != event_type:
                continue
            if since and event.time < since:
                continue
            if until and event.time > until:
                continue
            if object_id and not any(link.object_id == object_id for link in event.links):
                continue
            result.append(event)
        result.sort(key=lambda event: (event.time, event.id))
        return result[:limit]

    def query_objects(self, *, object_type: str | None = None, limit: int = 1000) -> list[OcelObject]:
        log = self.read()
        result = [obj for obj in log.objects.values() if not object_type or obj.type == object_type]
        result.sort(key=lambda obj: obj.id)
        return result[:limit]

    def events_for_object(self, object_id: str, limit: int = 1000) -> list[OcelEvent]:
        return self.query_events(object_id=object_id, limit=limit)

    def register_dataset(self, dataset: dict[str, object]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as connection:
            connection.executescript(_SCHEMA)
            connection.execute(
                """
                INSERT OR REPLACE INTO datasets
                    (id, path, checksum, created_at, event_count, object_count, manifest)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(dataset["id"]),
                    str(dataset.get("path") or dataset.get("ocel_path", "")),
                    str(dataset.get("checksum") or dataset.get("ocel_sha256", "")),
                    str(dataset["created_at"]),
                    int(dataset["event_count"]),
                    int(dataset["object_count"]),
                    json.dumps(dataset.get("manifest", {}), ensure_ascii=False, sort_keys=True),
                ),
            )
            connection.commit()

    def list_datasets(self) -> list[dict[str, object]]:
        if not self.path.exists():
            return []
        with sqlite3.connect(self.path) as connection:
            connection.row_factory = sqlite3.Row
            connection.executescript(_SCHEMA)
            rows = connection.execute(
                "SELECT id, path, checksum, created_at, event_count, object_count "
                "FROM datasets ORDER BY created_at"
            ).fetchall()
        return [dict(row) for row in rows]

    # ------------------------------------------------------------------
    # S6: coordinator interventions
    # ------------------------------------------------------------------

    def record_interventions(self, decisions: list[dict[str, object]], *, run_id: str = "") -> None:
        if not decisions:
            return
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as connection:
            connection.executescript(_SCHEMA)
            _ensure_intervention_columns(connection)
            connection.executemany(
                """
                INSERT INTO interventions
                    (work_id, run_id, intervention, utility, escalation, reason, rule, data, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        str(item.get("work_id", "")),
                        run_id,
                        str(item.get("intervention", "i0")),
                        float(item.get("utility", 0.0)),
                        1 if item.get("escalation") else 0,
                        str(item.get("reason", "")),
                        str(item.get("rule", "")),
                        json.dumps(list(item.get("data") or []), ensure_ascii=False),
                        now,
                    )
                    for item in decisions
                ],
            )
            connection.commit()

    def list_interventions(self, *, work_id: str | None = None, limit: int = 2000) -> list[dict[str, object]]:
        if not self.path.exists():
            return []
        with sqlite3.connect(self.path) as connection:
            connection.row_factory = sqlite3.Row
            connection.executescript(_SCHEMA)
            _ensure_intervention_columns(connection)
            if work_id:
                rows = connection.execute(
                    "SELECT * FROM interventions WHERE work_id = ? ORDER BY id DESC LIMIT ?",
                    (work_id, limit),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM interventions ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
        return [dict(row) for row in rows]

    def record_reaction(self, intervention_id: int, reaction: str) -> bool:
        if reaction not in ("opened", "replied", "ignored"):
            raise ValueError(f"unknown reaction: {reaction}")
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        with sqlite3.connect(self.path) as connection:
            connection.executescript(_SCHEMA)
            _ensure_intervention_columns(connection)
            cursor = connection.execute(
                "UPDATE interventions SET reaction = ?, reaction_at = ? WHERE id = ?",
                (reaction, now, intervention_id),
            )
            connection.commit()
            return cursor.rowcount > 0

    def weekly_counts(self, since: str) -> dict[str, int]:
        """Return intervention counts per work since an ISO timestamp."""
        if not self.path.exists():
            return {}
        with sqlite3.connect(self.path) as connection:
            connection.executescript(_SCHEMA)
            _ensure_intervention_columns(connection)
            rows = connection.execute(
                "SELECT work_id, COUNT(*) AS n FROM interventions "
                "WHERE created_at >= ? AND intervention != 'i0' GROUP BY work_id",
                (since,),
            ).fetchall()
        return {str(row[0]): int(row[1]) for row in rows}

