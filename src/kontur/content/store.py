"""SQLite persistence for the content layer.

The database is intentionally separate from the Git/OCEL database: the content
layer can be used on a plain folder of Markdown files without any repository.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterable, Sequence
from datetime import datetime, timezone
from pathlib import Path

from .model import (
    AgentMessage,
    AgentMessageDraft,
    Change,
    ChangeDraft,
    ChangeReview,
    Citation,
    CitationDraft,
    DependencyEdge,
    Document,
    Impact,
    ImpactDraft,
    Recommendation,
    RecommendationDraft,
    Source,
    SourceDraft,
)

_SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS documents (
    path TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    version INTEGER NOT NULL,
    content_hash TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_path TEXT NOT NULL,
    block_key TEXT NOT NULL,
    heading_path TEXT NOT NULL,
    change_type TEXT NOT NULL,
    severity TEXT NOT NULL,
    summary TEXT NOT NULL,
    old_text TEXT NOT NULL,
    new_text TEXT NOT NULL,
    old_source TEXT NOT NULL DEFAULT '',
    new_source TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    source_version INTEGER NOT NULL,
    target_version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    decided_at TEXT,
    FOREIGN KEY (doc_path) REFERENCES documents(path) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_changes_status ON changes(status, id);
CREATE INDEX IF NOT EXISTS idx_changes_doc ON changes(doc_path, id);

CREATE TABLE IF NOT EXISTS impacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    change_id INTEGER NOT NULL,
    target_path TEXT NOT NULL,
    target_heading TEXT NOT NULL,
    relation TEXT NOT NULL,
    reason TEXT NOT NULL,
    recommendation TEXT NOT NULL,
    severity TEXT NOT NULL,
    priority INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    source_path TEXT NOT NULL DEFAULT '',
    source_block_key TEXT,
    source_heading TEXT NOT NULL DEFAULT '',
    source_version INTEGER NOT NULL DEFAULT 0,
    target_block_key TEXT,
    FOREIGN KEY (change_id) REFERENCES changes(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_impacts_change ON impacts(change_id, id);
CREATE INDEX IF NOT EXISTS idx_impacts_status ON impacts(status, priority);

CREATE TABLE IF NOT EXISTS agent_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    agent TEXT NOT NULL,
    role TEXT NOT NULL,
    kind TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_agent_run ON agent_messages(run_id, id);

CREATE TABLE IF NOT EXISTS edges (
    source TEXT NOT NULL,
    source_block_key TEXT NOT NULL DEFAULT '',
    target TEXT NOT NULL,
    target_block_key TEXT NOT NULL DEFAULT '',
    relation TEXT NOT NULL,
    PRIMARY KEY (source, source_block_key, target, target_block_key, relation)
);

CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    work_key TEXT NOT NULL,
    number INTEGER NOT NULL,
    kind TEXT NOT NULL DEFAULT 'web',
    title TEXT NOT NULL,
    authors TEXT NOT NULL DEFAULT '',
    year TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    doi TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    doc_path TEXT NOT NULL DEFAULT '',
    raw TEXT NOT NULL DEFAULT '',
    origin TEXT NOT NULL DEFAULT 'bibliography',
    created_at TEXT NOT NULL,
    UNIQUE(work_key, number, origin)
);

CREATE INDEX IF NOT EXISTS idx_sources_work ON sources(work_key, number);

CREATE TABLE IF NOT EXISTS citations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_path TEXT NOT NULL,
    block_key TEXT NOT NULL,
    number INTEGER NOT NULL,
    source_id INTEGER,
    status TEXT NOT NULL DEFAULT 'missing',
    context TEXT NOT NULL DEFAULT '',
    anchor TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(doc_path, block_key, number),
    FOREIGN KEY (doc_path) REFERENCES documents(path) ON DELETE CASCADE,
    FOREIGN KEY (source_id) REFERENCES sources(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_citations_doc ON citations(doc_path, block_key);

CREATE TABLE IF NOT EXISTS recommendations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_path TEXT NOT NULL,
    block_key TEXT NOT NULL,
    kind TEXT NOT NULL,
    message TEXT NOT NULL,
    severity TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    anchor TEXT NOT NULL DEFAULT '',
    citation_id INTEGER,
    fingerprint TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    FOREIGN KEY (doc_path) REFERENCES documents(path) ON DELETE CASCADE,
    FOREIGN KEY (citation_id) REFERENCES citations(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_recommendations_doc ON recommendations(doc_path, status);

CREATE TABLE IF NOT EXISTS change_reviews (
    change_id INTEGER NOT NULL,
    reviewer_role TEXT NOT NULL,
    decision TEXT NOT NULL,
    comment TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY (change_id, reviewer_role),
    FOREIGN KEY (change_id) REFERENCES changes(id) ON DELETE CASCADE
);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


class ContentStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(_SCHEMA)
            self._migrate_changes(connection)
            self._migrate_impacts(connection)
            self._migrate_edges(connection)

    @staticmethod
    def _columns(connection: sqlite3.Connection, table: str) -> set[str]:
        rows = connection.execute(f"PRAGMA table_info({table})").fetchall()
        return {str(row["name"]) for row in rows}

    def _migrate_changes(self, connection: sqlite3.Connection) -> None:
        columns = self._columns(connection, "changes")
        additions = {
            "old_source": "TEXT NOT NULL DEFAULT ''",
            "new_source": "TEXT NOT NULL DEFAULT ''",
        }
        for name, definition in additions.items():
            if name not in columns:
                connection.execute(f"ALTER TABLE changes ADD COLUMN {name} {definition}")

    def _migrate_impacts(self, connection: sqlite3.Connection) -> None:
        columns = self._columns(connection, "impacts")
        additions = {
            "source_path": "TEXT NOT NULL DEFAULT ''",
            "source_block_key": "TEXT",
            "source_heading": "TEXT NOT NULL DEFAULT ''",
            "source_version": "INTEGER NOT NULL DEFAULT 0",
            "target_block_key": "TEXT",
        }
        for name, definition in additions.items():
            if name not in columns:
                connection.execute(f"ALTER TABLE impacts ADD COLUMN {name} {definition}")

    def _migrate_edges(self, connection: sqlite3.Connection) -> None:
        columns = self._columns(connection, "edges")
        if columns and not {"source_block_key", "target_block_key"} <= columns:
            # The edge table is derived data; it is safe to rebuild it.
            connection.execute("DROP TABLE edges")
            connection.executescript(
                """
                CREATE TABLE edges (
                    source TEXT NOT NULL,
                    source_block_key TEXT NOT NULL DEFAULT '',
                    target TEXT NOT NULL,
                    target_block_key TEXT NOT NULL DEFAULT '',
                    relation TEXT NOT NULL,
                    PRIMARY KEY (source, source_block_key, target, target_block_key, relation)
                );
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    # documents ---------------------------------------------------------

    def upsert_document(self, document: Document) -> Document:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO documents(path, title, role, content, version, content_hash, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    title=excluded.title,
                    role=excluded.role,
                    content=excluded.content,
                    version=excluded.version,
                    content_hash=excluded.content_hash,
                    updated_at=excluded.updated_at
                """,
                (
                    document.path,
                    document.title,
                    document.role,
                    document.content,
                    document.version,
                    document.content_hash,
                    document.updated_at,
                ),
            )
        return document

    def get_document(self, path: str) -> Document | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM documents WHERE path = ?", (path,)
            ).fetchone()
        return _document(row) if row else None

    def list_documents(self) -> list[Document]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM documents ORDER BY role, path"
            ).fetchall()
        return [_document(row) for row in rows]

    def count_documents(self) -> int:
        with self._connect() as connection:
            row = connection.execute("SELECT COUNT(*) AS n FROM documents").fetchone()
        return int(row["n"])

    # changes -----------------------------------------------------------

    def add_changes(
        self,
        drafts: Sequence[ChangeDraft],
        *,
        source_version: int,
        target_version: int,
        created_at: str | None = None,
    ) -> list[Change]:
        stamp = created_at or utc_now()
        result: list[Change] = []
        with self._connect() as connection:
            for draft in drafts:
                cursor = connection.execute(
                    """
                    INSERT INTO changes(
                        doc_path, block_key, heading_path, change_type, severity,
                        summary, old_text, new_text, old_source, new_source,
                        confidence, status, source_version, target_version, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)
                    """,
                    (
                        draft.doc_path,
                        draft.block_key,
                        draft.heading_path,
                        draft.change_type,
                        draft.severity,
                        draft.summary,
                        draft.old_text,
                        draft.new_text,
                        draft.old_source or draft.old_text,
                        draft.new_source or draft.new_text,
                        draft.confidence,
                        source_version,
                        target_version,
                        stamp,
                    ),
                )
                change = self._get_change(connection, int(cursor.lastrowid))
                if change is not None:
                    result.append(change)
        return result

    def get_change(self, change_id: int) -> Change | None:
        with self._connect() as connection:
            return self._get_change(connection, change_id)

    def _get_change(self, connection: sqlite3.Connection, change_id: int) -> Change | None:
        row = connection.execute(
            "SELECT * FROM changes WHERE id = ?", (change_id,)
        ).fetchone()
        return _change(row) if row else None

    def list_changes(
        self,
        *,
        status: str | None = None,
        doc_path: str | None = None,
        limit: int = 200,
    ) -> list[Change]:
        clauses: list[str] = []
        params: list[object] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if doc_path:
            clauses.append("doc_path = ?")
            params.append(doc_path)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(limit, 1000)))
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM changes {where} ORDER BY id DESC LIMIT ?", params
            ).fetchall()
        return [_change(row) for row in rows]

    def count_changes(self, status: str | None = None) -> int:
        with self._connect() as connection:
            if status:
                row = connection.execute(
                    "SELECT COUNT(*) AS n FROM changes WHERE status = ?", (status,)
                ).fetchone()
            else:
                row = connection.execute("SELECT COUNT(*) AS n FROM changes").fetchone()
        return int(row["n"])

    def supersede_pending_changes(self, doc_path: str, current_version: int) -> int:
        """Mark candidates from older document versions as superseded.

        A pending candidate points at a specific (source, target) version.  If
        the document was saved again, rejecting that old candidate could roll
        back newer text, so it must not stay in the actionable queue.
        """

        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE changes
                   SET status = 'superseded', decided_at = ?
                 WHERE doc_path = ? AND status = 'pending' AND target_version < ?
                """,
                (utc_now(), doc_path, current_version),
            )
        return int(cursor.rowcount)

    def decide_change(self, change_id: int, status: str) -> Change:
        if status not in {"confirmed", "rejected"}:
            raise ValueError("status must be confirmed or rejected")
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE changes SET status = ?, decided_at = ? "
                "WHERE id = ? AND status = 'pending'",
                (status, utc_now(), change_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(f"change {change_id} is missing or already decided")
            result = self._get_change(connection, change_id)
        if result is None:  # pragma: no cover - defensive
            raise KeyError(change_id)
        return result

    # impacts -----------------------------------------------------------

    def add_impacts(
        self,
        change_id: int,
        drafts: Iterable[ImpactDraft],
        *,
        created_at: str | None = None,
    ) -> list[Impact]:
        stamp = created_at or utc_now()
        result: list[Impact] = []
        with self._connect() as connection:
            change = self._get_change(connection, change_id)
            if change is None:
                raise KeyError(f"change {change_id} is missing")
            for draft in drafts:
                cursor = connection.execute(
                    """
                    INSERT INTO impacts(
                        change_id, target_path, target_heading, relation, reason,
                        recommendation, severity, priority, status, created_at,
                        source_path, source_block_key, source_heading, source_version,
                        target_block_key
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        change_id,
                        draft.target_path,
                        draft.target_heading,
                        draft.relation,
                        draft.reason,
                        draft.recommendation,
                        draft.severity,
                        draft.priority,
                        stamp,
                        change.doc_path,
                        change.block_key,
                        change.heading_path,
                        change.target_version,
                        draft.target_block_key,
                    ),
                )
                row = connection.execute(
                    "SELECT * FROM impacts WHERE id = ?", (cursor.lastrowid,)
                ).fetchone()
                if row:
                    result.append(_impact(row))
        return result

    def list_impacts(
        self, *, change_id: int | None = None, status: str | None = None
    ) -> list[Impact]:
        clauses: list[str] = []
        params: list[object] = []
        if change_id is not None:
            clauses.append("change_id = ?")
            params.append(change_id)
        if status:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM impacts {where} ORDER BY priority DESC, id", params
            ).fetchall()
        return [_impact(row) for row in rows]

    def resolve_impact(self, impact_id: int, status: str = "resolved") -> Impact:
        if status not in {"resolved", "dismissed"}:
            raise ValueError("status must be resolved or dismissed")
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE impacts SET status = ?, resolved_at = ? WHERE id = ?",
                (status, utc_now(), impact_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(impact_id)
            row = connection.execute(
                "SELECT * FROM impacts WHERE id = ?", (impact_id,)
            ).fetchone()
        if row is None:  # pragma: no cover - defensive
            raise KeyError(impact_id)
        return _impact(row)

    # agents ------------------------------------------------------------

    def add_agent_messages(
        self,
        run_id: str,
        drafts: Sequence[AgentMessageDraft],
        *,
        created_at: str | None = None,
    ) -> list[AgentMessage]:
        stamp = created_at or utc_now()
        result: list[AgentMessage] = []
        with self._connect() as connection:
            for draft in drafts:
                cursor = connection.execute(
                    """
                    INSERT INTO agent_messages(run_id, agent, role, kind, message, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (run_id, draft.agent, draft.role, draft.kind, draft.message, stamp),
                )
                row = connection.execute(
                    "SELECT * FROM agent_messages WHERE id = ?", (cursor.lastrowid,)
                ).fetchone()
                if row:
                    result.append(_agent_message(row))
        return result

    def list_agent_messages(self, limit: int = 50) -> list[AgentMessage]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM agent_messages ORDER BY id DESC LIMIT ?",
                (max(1, min(limit, 500)),),
            ).fetchall()
        return [_agent_message(row) for row in rows]

    # dependency edges --------------------------------------------------

    def replace_edges(self, edges: Sequence[DependencyEdge]) -> None:
        with self._connect() as connection:
            connection.execute("DELETE FROM edges")
            connection.executemany(
                "INSERT OR REPLACE INTO edges("
                "source, source_block_key, target, target_block_key, relation"
                ") VALUES (?, ?, ?, ?, ?)",
                [
                    (
                        edge.source,
                        edge.source_block_key or "",
                        edge.target,
                        edge.target_block_key or "",
                        edge.relation,
                    )
                    for edge in edges
                ],
            )

    def list_edges(self) -> list[DependencyEdge]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT source, source_block_key, target, target_block_key, relation "
                "FROM edges ORDER BY source, target"
            ).fetchall()
        return [
            DependencyEdge(
                source=row["source"],
                target=row["target"],
                relation=row["relation"],
                source_block_key=row["source_block_key"] or None,
                target_block_key=row["target_block_key"] or None,
            )
            for row in rows
        ]

    # sources -----------------------------------------------------------

    def upsert_source(self, draft: SourceDraft) -> Source:
        now = utc_now()
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO sources("
                "work_key, number, kind, title, authors, year, url, doi, note, "
                "doc_path, raw, origin, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(work_key, number, origin) DO UPDATE SET "
                "kind=excluded.kind, title=excluded.title, authors=excluded.authors, "
                "year=excluded.year, url=excluded.url, doi=excluded.doi, "
                "note=excluded.note, doc_path=excluded.doc_path, raw=excluded.raw",
                (
                    draft.work_key,
                    int(draft.number),
                    draft.kind,
                    draft.title,
                    draft.authors,
                    draft.year,
                    draft.url,
                    draft.doi,
                    draft.note,
                    draft.doc_path,
                    draft.raw,
                    draft.origin,
                    now,
                ),
            )
            row = connection.execute(
                "SELECT * FROM sources WHERE work_key=? AND number=? AND origin=?",
                (draft.work_key, int(draft.number), draft.origin),
            ).fetchone()
        if row is None:  # pragma: no cover - guarded by the upsert above
            raise RuntimeError("source was not stored")
        return _source(row)

    def get_source(self, source_id: int) -> Source | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM sources WHERE id=?", (int(source_id),)
            ).fetchone()
        return _source(row) if row else None

    def list_sources(self, work_key: str | None = None) -> list[Source]:
        with self._connect() as connection:
            if work_key is None:
                rows = connection.execute(
                    "SELECT * FROM sources ORDER BY work_key, number, origin"
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM sources WHERE work_key=? "
                    "ORDER BY number, origin",
                    (work_key,),
                ).fetchall()
        return [_source(row) for row in rows]

    def delete_source(self, source_id: int) -> None:
        with self._connect() as connection:
            connection.execute("DELETE FROM sources WHERE id=?", (int(source_id),))

    def delete_bibliography_sources(self, doc_path: str, keep_numbers: Iterable[int]) -> None:
        keep = {int(number) for number in keep_numbers}
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT id, number FROM sources WHERE doc_path=? AND origin='bibliography'",
                (doc_path,),
            ).fetchall()
            stale = [int(row["id"]) for row in rows if int(row["number"]) not in keep]
            if stale:
                connection.executemany(
                    "DELETE FROM sources WHERE id=?",
                    [(item,) for item in stale],
                )

    # citations ---------------------------------------------------------

    def replace_citations(self, doc_path: str, drafts: Sequence[CitationDraft]) -> None:
        now = utc_now()
        with self._connect() as connection:
            connection.execute("DELETE FROM citations WHERE doc_path=?", (doc_path,))
            connection.executemany(
                "INSERT OR REPLACE INTO citations("
                "doc_path, block_key, number, source_id, status, context, anchor, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        doc_path,
                        draft.block_key,
                        int(draft.number),
                        draft.source_id,
                        draft.status,
                        draft.context,
                        draft.anchor,
                        now,
                    )
                    for draft in drafts
                ],
            )

    def list_citations(
        self,
        doc_path: str | None = None,
        status: str | None = None,
    ) -> list[Citation]:
        clauses: list[str] = []
        params: list[object] = []
        if doc_path is not None:
            clauses.append("doc_path=?")
            params.append(doc_path)
        if status is not None:
            clauses.append("status=?")
            params.append(status)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM citations{where} ORDER BY doc_path, block_key, number",
                tuple(params),
            ).fetchall()
        return [_citation(row) for row in rows]

    # recommendations --------------------------------------------------

    def upsert_recommendations(self, drafts: Sequence[RecommendationDraft]) -> None:
        now = utc_now()
        with self._connect() as connection:
            connection.executemany(
                "INSERT INTO recommendations("
                "doc_path, block_key, kind, message, severity, status, anchor, "
                "citation_id, fingerprint, created_at"
                ") VALUES (?, ?, ?, ?, ?, 'open', ?, ?, ?, ?) "
                "ON CONFLICT(fingerprint) DO UPDATE SET "
                "message=excluded.message, severity=excluded.severity, "
                "anchor=excluded.anchor, citation_id=excluded.citation_id",
                [
                    (
                        draft.doc_path,
                        draft.block_key,
                        draft.kind,
                        draft.message,
                        draft.severity,
                        draft.anchor,
                        draft.citation_id,
                        draft.fingerprint,
                        now,
                    )
                    for draft in drafts
                ],
            )

    def list_recommendations(
        self,
        doc_path: str | None = None,
        status: str | None = None,
    ) -> list[Recommendation]:
        clauses: list[str] = []
        params: list[object] = []
        if doc_path is not None:
            clauses.append("doc_path=?")
            params.append(doc_path)
        if status is not None:
            clauses.append("status=?")
            params.append(status)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM recommendations{where} "
                "ORDER BY doc_path, block_key, id",
                tuple(params),
            ).fetchall()
        return [_recommendation(row) for row in rows]

    def resolve_recommendation(
        self,
        recommendation_id: int,
        status: str = "resolved",
    ) -> Recommendation:
        if status not in {"open", "resolved", "dismissed"}:
            raise ValueError(f"unknown recommendation status: {status}")
        with self._connect() as connection:
            connection.execute(
                "UPDATE recommendations SET status=?, resolved_at=? WHERE id=?",
                (status, None if status == "open" else utc_now(), int(recommendation_id)),
            )
            row = connection.execute(
                "SELECT * FROM recommendations WHERE id=?",
                (int(recommendation_id),),
            ).fetchone()
        if row is None:
            raise KeyError(f"recommendation {recommendation_id} not found")
        return _recommendation(row)

    def retire_recommendations(self, doc_path: str, fingerprints: Iterable[str]) -> None:
        keep = set(fingerprints)
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT id, fingerprint FROM recommendations "
                "WHERE doc_path=? AND status='open'",
                (doc_path,),
            ).fetchall()
            stale = [int(row["id"]) for row in rows if row["fingerprint"] not in keep]
            if stale:
                connection.executemany(
                    "UPDATE recommendations SET status='resolved', resolved_at=? "
                    "WHERE id=?",
                    [(utc_now(), item) for item in stale],
                )

    # reviews -----------------------------------------------------------

    def add_review(
        self,
        change_id: int,
        reviewer_role: str,
        decision: str,
        comment: str = "",
    ) -> ChangeReview:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO change_reviews("
                "change_id, reviewer_role, decision, comment, created_at"
                ") VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(change_id, reviewer_role) DO UPDATE SET "
                "decision=excluded.decision, comment=excluded.comment, "
                "created_at=excluded.created_at",
                (
                    int(change_id),
                    reviewer_role,
                    decision,
                    comment,
                    utc_now(),
                ),
            )
            row = connection.execute(
                "SELECT * FROM change_reviews WHERE change_id=? AND reviewer_role=?",
                (int(change_id), reviewer_role),
            ).fetchone()
        if row is None:  # pragma: no cover
            raise RuntimeError("review was not stored")
        return _change_review(row)

    def list_reviews(self, change_id: int) -> list[ChangeReview]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM change_reviews WHERE change_id=? "
                "ORDER BY created_at",
                (int(change_id),),
            ).fetchall()
        return [_change_review(row) for row in rows]


def _document(row: sqlite3.Row) -> Document:
    return Document(
        path=row["path"],
        title=row["title"],
        role=row["role"],
        content=row["content"],
        version=int(row["version"]),
        content_hash=row["content_hash"],
        updated_at=row["updated_at"],
    )


def _change(row: sqlite3.Row) -> Change:
    return Change(
        id=int(row["id"]),
        doc_path=row["doc_path"],
        block_key=row["block_key"],
        heading_path=row["heading_path"],
        change_type=row["change_type"],
        severity=row["severity"],
        summary=row["summary"],
        old_text=row["old_text"],
        new_text=row["new_text"],
        old_source=row["old_source"],
        new_source=row["new_source"],
        confidence=float(row["confidence"]),
        status=row["status"],
        source_version=int(row["source_version"]),
        target_version=int(row["target_version"]),
        created_at=row["created_at"],
        decided_at=row["decided_at"],
    )


def _impact(row: sqlite3.Row) -> Impact:
    return Impact(
        id=int(row["id"]),
        change_id=int(row["change_id"]),
        target_path=row["target_path"],
        target_heading=row["target_heading"],
        relation=row["relation"],
        reason=row["reason"],
        recommendation=row["recommendation"],
        severity=row["severity"],
        priority=int(row["priority"]),
        status=row["status"],
        created_at=row["created_at"],
        resolved_at=row["resolved_at"],
        source_path=row["source_path"],
        source_block_key=row["source_block_key"],
        source_heading=row["source_heading"],
        source_version=int(row["source_version"]),
        target_block_key=row["target_block_key"],
    )


def _agent_message(row: sqlite3.Row) -> AgentMessage:
    return AgentMessage(
        id=int(row["id"]),
        run_id=row["run_id"],
        agent=row["agent"],
        role=row["role"],
        kind=row["kind"],
        message=row["message"],
        created_at=row["created_at"],
    )


def _source(row: sqlite3.Row) -> Source:
    return Source(
        id=int(row["id"]),
        work_key=row["work_key"],
        number=int(row["number"]),
        kind=row["kind"],
        title=row["title"],
        authors=row["authors"],
        year=row["year"],
        url=row["url"],
        doi=row["doi"],
        note=row["note"],
        doc_path=row["doc_path"],
        raw=row["raw"],
        origin=row["origin"],
        created_at=row["created_at"],
    )


def _citation(row: sqlite3.Row) -> Citation:
    return Citation(
        id=int(row["id"]),
        doc_path=row["doc_path"],
        block_key=row["block_key"],
        number=int(row["number"]),
        source_id=int(row["source_id"]) if row["source_id"] is not None else None,
        status=row["status"],
        context=row["context"],
        anchor=row["anchor"],
        created_at=row["created_at"],
    )


def _recommendation(row: sqlite3.Row) -> Recommendation:
    return Recommendation(
        id=int(row["id"]),
        doc_path=row["doc_path"],
        block_key=row["block_key"],
        kind=row["kind"],
        message=row["message"],
        severity=row["severity"],
        status=row["status"],
        anchor=row["anchor"],
        citation_id=int(row["citation_id"]) if row["citation_id"] is not None else None,
        fingerprint=row["fingerprint"],
        created_at=row["created_at"],
        resolved_at=row["resolved_at"],
    )


def _change_review(row: sqlite3.Row) -> ChangeReview:
    return ChangeReview(
        change_id=int(row["change_id"]),
        reviewer_role=row["reviewer_role"],
        decision=row["decision"],
        comment=row["comment"],
        created_at=row["created_at"],
    )
