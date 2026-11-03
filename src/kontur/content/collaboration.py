"""Collaboration data collected by the content layer.

This module is deliberately additive: it uses the same SQLite database as
:mod:`kontur.content.store`, but keeps versions, the append-only event log,
work membership and version comments in their own tables.  Existing content
installations therefore keep working without a destructive migration.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .model import (
    ContentEvent,
    DocumentVersion,
    VersionComment,
    WorkMember,
    WorkSettings,
)
from .store import utc_now

_SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS work_settings (
    work_key TEXT PRIMARY KEY,
    mode TEXT NOT NULL DEFAULT 'solo',
    updated_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS work_members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    work_key TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    login TEXT NOT NULL,
    role TEXT NOT NULL,
    permissions TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    added_by INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    revoked_at TEXT,
    UNIQUE (work_key, user_id)
);

CREATE INDEX IF NOT EXISTS idx_members_work ON work_members(work_key, status);
CREATE INDEX IF NOT EXISTS idx_members_user ON work_members(user_id, status);

CREATE TABLE IF NOT EXISTS document_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_path TEXT NOT NULL,
    version INTEGER NOT NULL,
    content TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    author_id INTEGER NOT NULL DEFAULT 0,
    author_login TEXT NOT NULL DEFAULT '',
    actor_role TEXT NOT NULL DEFAULT 'author',
    parent_version INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    UNIQUE (doc_path, version)
);

CREATE INDEX IF NOT EXISTS idx_versions_doc ON document_versions(doc_path, version);

CREATE TABLE IF NOT EXISTS content_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    work_key TEXT NOT NULL,
    doc_path TEXT,
    version INTEGER,
    actor_id INTEGER NOT NULL DEFAULT 0,
    actor_login TEXT NOT NULL DEFAULT '',
    actor_role TEXT NOT NULL DEFAULT 'author',
    event_type TEXT NOT NULL,
    block_key TEXT,
    payload TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_work ON content_events(work_key, id);
CREATE INDEX IF NOT EXISTS idx_events_doc ON content_events(doc_path, id);

CREATE TABLE IF NOT EXISTS version_comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    work_key TEXT NOT NULL,
    doc_path TEXT NOT NULL,
    version INTEGER NOT NULL,
    block_key TEXT,
    anchor TEXT NOT NULL DEFAULT '',
    author_id INTEGER NOT NULL DEFAULT 0,
    author_login TEXT NOT NULL DEFAULT '',
    author_role TEXT NOT NULL DEFAULT 'author',
    body TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL,
    resolved_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_comments_doc ON version_comments(doc_path, version, id);
CREATE INDEX IF NOT EXISTS idx_comments_work ON version_comments(work_key, status);
"""


class CollaborationStore:
    """SQLite persistence for versions, events, members and comments."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    # work settings / membership ---------------------------------------

    def ensure_work(self, work_key: str) -> WorkSettings:
        now = utc_now()
        with self._connect() as connection:
            connection.execute(
                "INSERT OR IGNORE INTO work_settings(work_key, mode, updated_by, updated_at) "
                "VALUES (?, 'solo', '', ?)",
                (work_key, now),
            )
        return self.settings(work_key)

    def settings(self, work_key: str) -> WorkSettings:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM work_settings WHERE work_key=?", (work_key,)
            ).fetchone()
            if row is None:
                connection.execute(
                    "INSERT INTO work_settings(work_key, mode, updated_by, updated_at) "
                    "VALUES (?, 'solo', '', ?)",
                    (work_key, utc_now()),
                )
                row = connection.execute(
                    "SELECT * FROM work_settings WHERE work_key=?", (work_key,)
                ).fetchone()
        return WorkSettings(
            work_key=str(row["work_key"]),
            mode=str(row["mode"]),
            updated_by=str(row["updated_by"]),
            updated_at=str(row["updated_at"]),
        )

    def set_mode(self, work_key: str, mode: str, updated_by: str) -> WorkSettings:
        if mode not in {"solo", "advisory", "approval"}:
            raise ValueError("mode must be solo, advisory or approval")
        self.ensure_work(work_key)
        with self._connect() as connection:
            connection.execute(
                "UPDATE work_settings SET mode=?, updated_by=?, updated_at=? WHERE work_key=?",
                (mode, updated_by, utc_now(), work_key),
            )
        return self.settings(work_key)

    def add_member(
        self,
        work_key: str,
        user_id: int,
        login: str,
        role: str,
        permissions: tuple[str, ...],
        added_by: int = 0,
    ) -> WorkMember:
        if role not in {"author", "supervisor"}:
            raise ValueError("role must be author or supervisor")
        allowed = {"comment", "edit"}
        cleaned = tuple(value for value in dict.fromkeys(permissions) if value in allowed)
        if role == "author":
            cleaned = ("comment", "edit")
        if role == "supervisor" and not cleaned:
            cleaned = ("comment",)
        now = utc_now()
        self.ensure_work(work_key)
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO work_members(
                    work_key, user_id, login, role, permissions, status, added_by, created_at
                ) VALUES (?, ?, ?, ?, ?, 'active', ?, ?)
                ON CONFLICT(work_key, user_id) DO UPDATE SET
                    login=excluded.login,
                    role=excluded.role,
                    permissions=excluded.permissions,
                    status='active',
                    revoked_at=NULL
                """,
                (work_key, user_id, login, role, ",".join(cleaned), added_by, now),
            )
        if role == "supervisor" and self.settings(work_key).mode == "solo":
            self.set_mode(work_key, "advisory", login)
        return self.member(work_key, user_id)

    def remove_member(self, work_key: str, user_id: int) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE work_members SET status='revoked', revoked_at=? "
                "WHERE work_key=? AND user_id=? AND status='active'",
                (utc_now(), work_key, user_id),
            )

    def member(self, work_key: str, user_id: int) -> WorkMember:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM work_members WHERE work_key=? AND user_id=? AND status='active'",
                (work_key, user_id),
            ).fetchone()
        if row is None:
            raise KeyError(f"active member {user_id} not found for {work_key}")
        return _member(row)

    def members(self, work_key: str, *, include_revoked: bool = False) -> list[WorkMember]:
        query = "SELECT * FROM work_members WHERE work_key=?"
        args: list[object] = [work_key]
        if not include_revoked:
            query += " AND status='active'"
        query += " ORDER BY role='author' DESC, id"
        with self._connect() as connection:
            rows = connection.execute(query, args).fetchall()
        return [_member(row) for row in rows]

    # immutable versions and event log ---------------------------------

    def record_version(
        self,
        doc_path: str,
        version: int,
        content: str,
        content_hash: str,
        *,
        author_id: int = 0,
        author_login: str = "",
        actor_role: str = "author",
        parent_version: int = 0,
    ) -> DocumentVersion:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO document_versions(
                    doc_path, version, content, content_hash, author_id,
                    author_login, actor_role, parent_version, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    doc_path,
                    version,
                    content,
                    content_hash,
                    author_id,
                    author_login,
                    actor_role,
                    parent_version,
                    utc_now(),
                ),
            )
        return self.version(doc_path, version)

    def versions(self, doc_path: str) -> list[DocumentVersion]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM document_versions WHERE doc_path=? ORDER BY version DESC",
                (doc_path,),
            ).fetchall()
        return [_version(row) for row in rows]

    def version(self, doc_path: str, version: int) -> DocumentVersion:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM document_versions WHERE doc_path=? AND version=?",
                (doc_path, version),
            ).fetchone()
        if row is None:
            raise KeyError(f"version {version} not found for {doc_path}")
        return _version(row)

    def record_event(
        self,
        work_key: str,
        event_type: str,
        *,
        doc_path: str | None = None,
        version: int | None = None,
        actor_id: int = 0,
        actor_login: str = "",
        actor_role: str = "author",
        block_key: str | None = None,
        payload: str = "",
    ) -> int:
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO content_events(
                    work_key, doc_path, version, actor_id, actor_login,
                    actor_role, event_type, block_key, payload, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    work_key,
                    doc_path,
                    version,
                    actor_id,
                    actor_login,
                    actor_role,
                    event_type,
                    block_key,
                    payload,
                    utc_now(),
                ),
            )
            return int(cursor.lastrowid)

    def events(
        self,
        *,
        work_key: str | None = None,
        doc_path: str | None = None,
        limit: int = 200,
    ) -> list[ContentEvent]:
        query = "SELECT * FROM content_events WHERE 1=1"
        args: list[object] = []
        if work_key is not None:
            query += " AND work_key=?"
            args.append(work_key)
        if doc_path is not None:
            query += " AND doc_path=?"
            args.append(doc_path)
        query += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        with self._connect() as connection:
            rows = connection.execute(query, args).fetchall()
        return [_event(row) for row in rows]

    # comments ---------------------------------------------------------

    def add_comment(
        self,
        work_key: str,
        doc_path: str,
        version: int,
        body: str,
        *,
        block_key: str | None = None,
        anchor: str = "",
        author_id: int = 0,
        author_login: str = "",
        author_role: str = "author",
    ) -> VersionComment:
        text = body.strip()
        if not text:
            raise ValueError("comment body must not be empty")
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO version_comments(
                    work_key, doc_path, version, block_key, anchor, author_id,
                    author_login, author_role, body, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?)
                """,
                (
                    work_key,
                    doc_path,
                    version,
                    block_key,
                    anchor.strip(),
                    author_id,
                    author_login,
                    author_role,
                    text,
                    utc_now(),
                ),
            )
            comment_id = int(cursor.lastrowid)
        return self.comment(comment_id)

    def comment(self, comment_id: int) -> VersionComment:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM version_comments WHERE id=?", (comment_id,)
            ).fetchone()
        if row is None:
            raise KeyError(f"comment {comment_id} not found")
        return _comment(row)

    def comments(
        self,
        *,
        work_key: str | None = None,
        doc_path: str | None = None,
        version: int | None = None,
        status: str | None = None,
    ) -> list[VersionComment]:
        query = "SELECT * FROM version_comments WHERE 1=1"
        args: list[object] = []
        for column, value in (
            ("work_key", work_key),
            ("doc_path", doc_path),
            ("version", version),
            ("status", status),
        ):
            if value is not None:
                query += f" AND {column}=?"
                args.append(value)
        query += " ORDER BY id"
        with self._connect() as connection:
            rows = connection.execute(query, args).fetchall()
        return [_comment(row) for row in rows]

    def resolve_comment(self, comment_id: int) -> VersionComment:
        with self._connect() as connection:
            connection.execute(
                "UPDATE version_comments SET status='resolved', resolved_at=? WHERE id=?",
                (utc_now(), comment_id),
            )
        return self.comment(comment_id)

    # aggregate counters ------------------------------------------------

    def stats(self) -> dict[str, int]:
        with self._connect() as connection:
            def count(table: str, where: str = "") -> int:
                row = connection.execute(f"SELECT COUNT(*) AS n FROM {table} {where}").fetchone()
                return int(row["n"])

            return {
                "members": count("work_members", "WHERE status='active'"),
                "supervisors": count(
                    "work_members", "WHERE status='active' AND role='supervisor'"
                ),
                "versions": count("document_versions"),
                "events": count("content_events"),
                "comments": count("version_comments"),
                "open_comments": count("version_comments", "WHERE status='open'"),
                "approval_works": count("work_settings", "WHERE mode='approval'"),
            }


def _member(row: sqlite3.Row) -> WorkMember:
    permissions = tuple(value for value in str(row["permissions"]).split(",") if value)
    return WorkMember(
        id=int(row["id"]),
        work_key=str(row["work_key"]),
        user_id=int(row["user_id"]),
        login=str(row["login"]),
        role=str(row["role"]),
        permissions=permissions,
        status=str(row["status"]),
        added_by=int(row["added_by"]),
        created_at=str(row["created_at"]),
        revoked_at=row["revoked_at"],
    )


def _version(row: sqlite3.Row) -> DocumentVersion:
    return DocumentVersion(
        id=int(row["id"]),
        doc_path=str(row["doc_path"]),
        version=int(row["version"]),
        content=str(row["content"]),
        content_hash=str(row["content_hash"]),
        author_id=int(row["author_id"]),
        author_login=str(row["author_login"]),
        actor_role=str(row["actor_role"]),
        parent_version=int(row["parent_version"]),
        created_at=str(row["created_at"]),
    )


def _event(row: sqlite3.Row) -> ContentEvent:
    return ContentEvent(
        id=int(row["id"]),
        work_key=str(row["work_key"]),
        doc_path=row["doc_path"],
        version=row["version"],
        actor_id=int(row["actor_id"]),
        actor_login=str(row["actor_login"]),
        actor_role=str(row["actor_role"]),
        event_type=str(row["event_type"]),
        block_key=row["block_key"],
        payload=str(row["payload"]),
        created_at=str(row["created_at"]),
    )


def _comment(row: sqlite3.Row) -> VersionComment:
    return VersionComment(
        id=int(row["id"]),
        work_key=str(row["work_key"]),
        doc_path=str(row["doc_path"]),
        version=int(row["version"]),
        block_key=row["block_key"],
        anchor=str(row["anchor"]),
        author_id=int(row["author_id"]),
        author_login=str(row["author_login"]),
        author_role=str(row["author_role"]),
        body=str(row["body"]),
        status=str(row["status"]),
        created_at=str(row["created_at"]),
        resolved_at=row["resolved_at"],
    )
