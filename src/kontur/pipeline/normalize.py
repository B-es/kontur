"""Normalize raw Git commits into the object-centric event log."""

from __future__ import annotations

import mimetypes
from datetime import datetime, timezone
from typing import Iterable

from ..domain.ids import stable_id
from ..domain.ocel import Attribute, EventObjectLink, OcelEvent, OcelLog, OcelObject
from ..domain.ontology import Ontology, load_ontology
from ..domain.pseudonymize import email_digest, pseudonym_for_email, redact_text
from ..domain.security import AliasVault, is_bot
from ..domain.work import WorkSpec
from ..ports.git_source import RawCommit


def to_utc_iso(value: str) -> str:
    """Convert a Git ISO-8601 timestamp to a canonical UTC ``...Z`` string."""
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return (
        parsed.astimezone(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _media_type(path: str) -> str:
    return mimetypes.guess_type(path)[0] or "application/octet-stream"


def _work_attributes(work: WorkSpec) -> tuple[Attribute, ...]:
    attributes = [
        Attribute(name="kind", value=work.kind),
        Attribute(name="title", value=work.title),
    ]
    if work.deadline:
        attributes.append(Attribute(name="deadline", value=work.deadline))
    return tuple(attributes)


def build_ocel(
    commits: Iterable[RawCommit],
    work: WorkSpec,
    ontology: Ontology | None = None,
    salt: str = "",
    alias_vault: AliasVault | None = None,
) -> OcelLog:
    """Build a complete OCEL log for one work from normalized Git commits."""
    ontology = ontology or load_ontology()
    log = OcelLog(object_types=ontology.object_types, event_types=ontology.event_types)
    log.add_object(OcelObject(id=work.id, type="work", attributes=_work_attributes(work)))

    seen_students: dict[str, str] = {}
    seen_artifacts: set[str] = set()

    for commit in commits:
        if is_bot(commit.author_name, commit.author_email):
            continue
        digest = email_digest(commit.author_email, salt=salt)
        student_id = stable_id("student", digest)
        if student_id not in seen_students:
            seen_students[student_id] = commit.author_email
            if alias_vault is not None:
                alias_vault.put(commit.author_email)
            log.add_object(
                OcelObject(
                    id=student_id,
                    type="student",
                    attributes=(
                        Attribute(
                            name="pseudonym",
                            value=pseudonym_for_email(commit.author_email, salt=salt),
                        ),
                    ),
                )
            )

        links = [
            EventObjectLink(object_id=student_id, qualifier="author"),
            EventObjectLink(object_id=work.id, qualifier="relates_to_work"),
        ]
        changed_paths: set[str] = set()
        for change in commit.files:
            if not change.path or change.path in changed_paths:
                continue
            changed_paths.add(change.path)
            artifact_id = stable_id("artifact", work.id, change.path)
            if artifact_id not in seen_artifacts:
                seen_artifacts.add(artifact_id)
                log.add_object(
                    OcelObject(
                        id=artifact_id,
                        type="artifact",
                        attributes=(
                            Attribute(name="path", value=change.path),
                            Attribute(name="media_type", value=_media_type(change.path)),
                        ),
                    )
                )
            links.append(EventObjectLink(object_id=artifact_id, qualifier="changes"))

        event_id = stable_id("event", "commit", work.id, commit.sha)
        log.add_event(
            OcelEvent(
                id=event_id,
                type="commit",
                time=to_utc_iso(commit.committer_date),
                attributes=(
                    Attribute(name="sha", value=commit.sha),
                    Attribute(name="source", value="git"),
                    Attribute(name="message", value=redact_text(commit.message)),
                    Attribute(name="author_date", value=to_utc_iso(commit.author_date)),
                    Attribute(
                        name="committer_date", value=to_utc_iso(commit.committer_date)
                    ),
                    Attribute(name="insertions", value=commit.insertions),
                    Attribute(name="deletions", value=commit.deletions),
                    Attribute(name="files_changed", value=len(changed_paths)),
                    Attribute(name="is_merge", value=commit.is_merge),
                    Attribute(name="parent_count", value=len(commit.parents)),
                    Attribute(name="parents", value=",".join(commit.parents)),
                    Attribute(name="branches", value=",".join(getattr(commit, "branches", ()))),
                    Attribute(name="tags", value=",".join(getattr(commit, "tags", ()))),
                ),
                links=tuple(links),
            )
        )

    return log
