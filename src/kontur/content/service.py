"""Application service for the content layer.

The service owns the workflow that the thesis needs to demonstrate:

    scan/save -> candidate semantic changes -> human confirms -> impacts

No impact is created before a human confirms that a real semantic change
occurred.  Agents only read confirmed changes and open impacts.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from .collaboration import CollaborationStore
from .diff import SemanticAnalyzer, create_semantic_analyzer, diff_document
from .docx_export import DocxTemplate, export_docx, load_templates, save_template
from .graph import DocumentGraph, build_document_graph
from .model import (
    Change,
    ChangeDraft,
    ChangeReview,
    Citation,
    CitationDraft,
    ContentEvent,
    DependencyEdge,
    Document,
    DocumentVersion,
    Impact,
    ImpactDraft,
    ProjectConfig,
    Recommendation,
    ReviewMode,
    ScanResult,
    SaveResult,
    Source,
    SourceDraft,
    SupervisionMode,
    VersionComment,
    Work,
    WorkMember,
    WorkSettings,
)
from .parser import parse_markdown
from .registry import DEFAULT_REGISTRY, DocumentTypeRegistry
from .sources import (
    is_bibliography_block,
    parse_bibliography,
    parse_citations,
    recommendations_for_citation,
)
from .store import ContentStore, content_hash, utc_now

SUMMARY_NAMES = {
    "введение.md",
    "intro.md",
    "introduction.md",
    "abstract.md",
    "аннотация.md",
    "summary.md",
    "заключение.md",
    "conclusion.md",
}

INTRO_HEADINGS = {"введение", "вступление", "introduction", "abstract", "аннотация"}
CONCLUSION_HEADINGS = {"заключение", "выводы", "conclusion", "conclusions", "summary"}

_UNSAFE_TITLE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def actor_fields(actor: dict[str, object] | None) -> tuple[int, str, str]:
    """Return (user_id, login, role) for local and authenticated actors."""
    if not actor:
        return 0, "local", "author"
    try:
        user_id = int(actor.get("sub", 0) or 0)
    except (TypeError, ValueError):
        user_id = 0
    login = str(actor.get("login") or "local")
    role = str(actor.get("role") or "author")
    return user_id, login, role


class ContentProject:
    def __init__(
        self,
        root: str | Path,
        *,
        content_dir: str | None = None,
        db_path: str | Path | None = None,
        registry: DocumentTypeRegistry = DEFAULT_REGISTRY,
        analyzer: SemanticAnalyzer | None = None,
        config: ProjectConfig | None = None,
        local_mode: bool = False,
    ) -> None:
        self.root = Path(root).resolve()
        self.local_mode = bool(local_mode)
        self.root.mkdir(parents=True, exist_ok=True)
        self.config = config or load_project_config(self.root)
        configured_dir = content_dir or self.config.content_dir or "documents"
        configured_dir = str(configured_dir).strip().strip("/\\")
        if configured_dir in {"", "."}:
            self.content_dir = "."
            self.content_root = self.root
        else:
            if Path(configured_dir).is_absolute() or ".." in Path(configured_dir).parts:
                raise ValueError("content_dir must be a relative path inside the project")
            self.content_dir = configured_dir
            self.content_root = self.root / configured_dir
        self.content_root.mkdir(parents=True, exist_ok=True)
        self.registry = registry
        self.analyzer = analyzer or create_semantic_analyzer()
        default_db = self.root / ".kontur" / (self.content_dir if self.content_dir != "." else "root") / "content.sqlite"
        self.store = ContentStore(db_path or default_db)
        self.collab = CollaborationStore(self.store.path)

    # indexing ----------------------------------------------------------

    def scan(self) -> ScanResult:
        indexed = updated = unchanged = 0
        all_changes: list[Change] = []
        for path in self._iter_document_paths():
            relative = self._relative(path)
            content = self.registry.read(path)
            parsed = self.registry.parse(relative, content)
            role = self._role_for(relative)
            digest = self.registry.digest(path, content)
            existing = self.store.get_document(relative)
            if existing is None:
                document = Document(
                    path=relative,
                    title=parsed.title,
                    role=role,
                    content=content,
                    version=1,
                    content_hash=digest,
                    updated_at=utc_now(),
                )
                self.store.upsert_document(document)
                self.collab.record_version(
                    relative,
                    1,
                    content,
                    digest,
                    author_login="scan",
                    actor_role="system",
                )
                self.collab.ensure_work(self.work_key_for(relative))
                self.collab.record_event(
                    self.work_key_for(relative),
                    "document_indexed",
                    doc_path=relative,
                    version=1,
                    actor_login="scan",
                    actor_role="system",
                )
                indexed += 1
                continue
            if existing.content_hash == digest:
                unchanged += 1
                continue
            drafts = diff_document(
                existing.content,
                content,
                relative,
                registry=self.registry,
                analyzer=self.analyzer,
            )
            document = Document(
                path=relative,
                title=parsed.title,
                role=role,
                content=content,
                version=existing.version + 1,
                content_hash=digest,
                updated_at=utc_now(),
            )
            self.store.upsert_document(document)
            self.collab.record_version(
                relative,
                document.version,
                content,
                digest,
                author_login="scan",
                actor_role="system",
                parent_version=existing.version,
            )
            self.collab.ensure_work(self.work_key_for(relative))
            self.collab.record_event(
                self.work_key_for(relative),
                "document_scanned",
                doc_path=relative,
                version=document.version,
                actor_login="scan",
                actor_role="system",
                payload=str(len(drafts)),
            )
            self.store.supersede_pending_changes(relative, document.version)
            all_changes.extend(
                self.store.add_changes(
                    drafts,
                    source_version=existing.version,
                    target_version=document.version,
                )
            )
            updated += 1
        self.refresh_sources()
        self.refresh_edges()
        return ScanResult(
            indexed=indexed,
            updated=updated,
            unchanged=unchanged,
            changes=tuple(all_changes),
        )

    def save_document(
        self,
        path: str | Path,
        content: str,
        *,
        actor: dict[str, object] | None = None,
        actor_role: str | None = None,
        publish: bool = False,
    ) -> SaveResult:
        relative = self._relative(path)
        user_id, login, role = actor_fields(actor)
        role = actor_role or role
        if not self.registry.supports(relative):
            raise ValueError(f"unsupported document type: {relative}")
        if not self.registry.editable(relative):
            raise ValueError(f"document type is read-only: {relative}")
        parsed = self.registry.parse(relative, content)
        digest = self.registry.digest(relative, content)
        existing = self.store.get_document(relative)
        if existing is not None and existing.content_hash == digest:
            return SaveResult(document=existing, changes=(), created=False)
        created = existing is None
        version = 1 if created else existing.version + 1
        target = self.content_root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        drafts: Sequence[ChangeDraft] = ()
        if existing is not None:
            drafts = diff_document(
                existing.content,
                content,
                relative,
                registry=self.registry,
                analyzer=self.analyzer,
            )
        document = Document(
            path=relative,
            title=parsed.title,
            role=self._role_for(relative),
            content=content,
            version=version,
            content_hash=digest,
            updated_at=utc_now(),
        )
        self.store.upsert_document(document)
        self.collab.record_version(
            relative,
            version,
            content,
            digest,
            author_id=user_id,
            author_login=login,
            actor_role=role,
            parent_version=existing.version if existing else 0,
        )
        work_key = self.work_key_for(relative)
        self.collab.ensure_work(work_key)
        self.collab.record_event(
            work_key,
            "document_created" if created else "document_saved",
            doc_path=relative,
            version=version,
            actor_id=user_id,
            actor_login=login,
            actor_role=role,
            payload=str(len(drafts)),
        )
        self.store.supersede_pending_changes(relative, document.version)
        changes = (
            self.store.add_changes(
                drafts,
                source_version=existing.version if existing else 0,
                target_version=version,
            )
            if existing is not None
            else []
        )
        if publish and role in {"mentor", "admin", "supervisor"}:
            for change in changes:
                self.decide_change(change.id, "confirmed", actor=actor)
        self.refresh_sources()
        self.refresh_edges()
        return SaveResult(document=document, changes=tuple(changes), created=created)

    def _iter_document_paths(self) -> Iterable[Path]:
        for path in sorted(self.content_root.rglob("*")):
            if path.is_dir():
                continue
            relative_parts = path.relative_to(self.content_root).parts
            if any(part.startswith(".") for part in relative_parts):
                continue
            if not self.registry.supports(path):
                continue
            yield path

    def _relative(self, path: str | Path) -> str:
        candidate = Path(path)
        if candidate.is_absolute():
            resolved = candidate.resolve()
            try:
                return resolved.relative_to(self.content_root).as_posix()
            except ValueError as exc:
                raise ValueError(f"path is outside content directory: {path}") from exc
        resolved = (self.content_root / candidate).resolve()
        try:
            return resolved.relative_to(self.content_root).as_posix()
        except ValueError as exc:
            raise ValueError(f"path is outside content directory: {path}") from exc

    def _role_for(self, relative: str) -> str:
        if relative in self.config.summary_documents:
            return "summary"
        if Path(relative).name.lower() in SUMMARY_NAMES:
            return "summary"
        return "body"

    # works -------------------------------------------------------------

    @staticmethod
    def work_key_for(path: str) -> str:
        """A work is the first path segment for a folder-group, else the file."""
        return path.split("/", 1)[0] if "/" in path else path

    def list_works(self) -> list[Work]:
        grouped: dict[str, list[Document]] = {}
        for document in self.store.list_documents():
            grouped.setdefault(self.work_key_for(document.path), []).append(document)
        works: list[Work] = []
        for key, documents in grouped.items():
            group = any("/" in document.path for document in documents)
            kind = "group" if group else "monolith"
            title = key if group else Path(key).stem
            summary_documents = tuple(
                document.path
                for document in documents
                if document.role == "summary"
                or Path(document.path).name.lower() in SUMMARY_NAMES
            )
            works.append(
                Work(
                    key=key,
                    title=title,
                    kind=kind,
                    root=key,
                    documents=tuple(sorted(document.path for document in documents)),
                    summary_documents=summary_documents,
                )
            )
        return sorted(works, key=lambda work: (work.kind != "group", work.title.lower()))

    def work_for(self, path: str) -> Work | None:
        key = self.work_key_for(path)
        return next((work for work in self.list_works() if work.key == key), None)

    def work_by_key(self, key: str) -> Work | None:
        return next((work for work in self.list_works() if work.key == key), None)

    def create_work(
        self,
        title: str,
        kind: str,
        *,
        actor: dict[str, object] | None = None,
    ) -> Work:
        """Create a folder-group or a monolith file and return the new work."""
        if kind not in {"group", "monolith"}:
            raise ValueError("kind must be group or monolith")
        clean = _UNSAFE_TITLE.sub("", title).strip().strip(".") or "Работа"
        if kind == "group":
            folder = clean
            suffix = 2
            while (self.content_root / folder).exists():
                folder = f"{clean} {suffix}"
                suffix += 1
            self.content_root.joinpath(folder).mkdir(parents=True, exist_ok=True)
            path = f"{folder}/Введение.md"
            self.collab.ensure_work(folder)
            self.save_document(path, "# Введение\n\n", actor=actor)
        else:
            stem = clean
            suffix = 2
            while (self.content_root / f"{stem}.md").exists():
                stem = f"{clean} {suffix}"
                suffix += 1
            path = f"{stem}.md"
            self.collab.ensure_work(path)
            self.save_document(path, f"# {clean}\n\n", actor=actor)
        work = self.work_by_key(self.work_key_for(path))
        if work is None:  # pragma: no cover - defensive
            raise RuntimeError("work was not created")
        user_id, login, role = actor_fields(actor)
        self.collab.add_member(work.key, user_id, login, "author", ("comment", "edit"), added_by=user_id)
        return work

    # collaboration -----------------------------------------------------

    def work_settings(self, work_key: str) -> WorkSettings:
        return self.collab.settings(work_key)

    def work_members(self, work_key: str) -> list[WorkMember]:
        return self.collab.members(work_key)

    def _active_member(self, work_key: str, actor: dict[str, object] | None) -> WorkMember | None:
        user_id, _, _ = actor_fields(actor)
        return next(
            (member for member in self.collab.members(work_key) if member.user_id == user_id),
            None,
        )

    def can_view_work(self, work_key: str, actor: dict[str, object] | None) -> bool:
        _, _, role = actor_fields(actor)
        if role == "admin":
            return True
        members = self.collab.members(work_key)
        if not members:
            return True  # legacy/unclaimed work
        return self._active_member(work_key, actor) is not None

    def can_manage_work(self, work_key: str, actor: dict[str, object] | None) -> bool:
        _, _, role = actor_fields(actor)
        if role == "admin":
            return True
        members = self.collab.members(work_key)
        if not members:
            return True
        member = self._active_member(work_key, actor)
        return member is not None and member.role == "author"

    def can_supervise(self, work_key: str, actor: dict[str, object] | None) -> bool:
        _, _, role = actor_fields(actor)
        if role == "admin":
            return True
        member = self._active_member(work_key, actor)
        return member is not None and member.role == "supervisor"

    def can_edit_document(self, path: str, actor: dict[str, object] | None) -> bool:
        work_key = self.work_key_for(path)
        if not self.can_view_work(work_key, actor):
            return False
        _, _, role = actor_fields(actor)
        if role == "admin":
            return True
        members = self.collab.members(work_key)
        if not members:
            return True
        member = self._active_member(work_key, actor)
        if member is None:
            return False
        return member.role == "author" or member.can_edit

    def can_comment(self, path: str, actor: dict[str, object] | None) -> bool:
        work_key = self.work_key_for(path)
        if not self.can_view_work(work_key, actor):
            return False
        _, _, role = actor_fields(actor)
        if role == "admin":
            return True
        members = self.collab.members(work_key)
        if not members:
            return True
        member = self._active_member(work_key, actor)
        return member is not None and member.can_comment

    def add_supervisor(
        self,
        work_key: str,
        user_id: int,
        login: str,
        *,
        permissions: Sequence[str] = ("comment",),
        actor: dict[str, object] | None = None,
    ) -> WorkMember:
        if not self.can_manage_work(work_key, actor):
            raise PermissionError("only the work author can add supervisors")
        actor_id, actor_login, actor_role = actor_fields(actor)
        member = self.collab.add_member(
            work_key,
            int(user_id),
            login,
            "supervisor",
            tuple(permissions),
            added_by=actor_id,
        )
        self.collab.record_event(
            work_key,
            "supervisor_added",
            actor_id=actor_id,
            actor_login=actor_login,
            actor_role=actor_role,
            payload=f"{login}:{','.join(member.permissions)}",
        )
        return member

    def remove_supervisor(
        self,
        work_key: str,
        user_id: int,
        *,
        actor: dict[str, object] | None = None,
    ) -> None:
        if not self.can_manage_work(work_key, actor) and not self.can_supervise(work_key, actor):
            raise PermissionError("only the author or a supervisor can remove a supervisor")
        self.collab.remove_member(work_key, int(user_id))
        actor_id, actor_login, actor_role = actor_fields(actor)
        self.collab.record_event(
            work_key,
            "supervisor_removed",
            actor_id=actor_id,
            actor_login=actor_login,
            actor_role=actor_role,
            payload=str(user_id),
        )

    def set_supervision_mode(
        self,
        work_key: str,
        mode: str,
        *,
        actor: dict[str, object] | None = None,
    ) -> WorkSettings:
        if not self.can_supervise(work_key, actor):
            raise PermissionError("only a supervisor or admin can change the supervision mode")
        settings = self.collab.set_mode(work_key, mode, actor_fields(actor)[1])
        actor_id, actor_login, actor_role = actor_fields(actor)
        self.collab.record_event(
            work_key,
            "supervision_mode_changed",
            actor_id=actor_id,
            actor_login=actor_login,
            actor_role=actor_role,
            payload=mode,
        )
        return settings

    def document_versions(self, path: str) -> list[DocumentVersion]:
        return self.collab.versions(self._relative(path))

    def document_version(self, path: str, version: int) -> DocumentVersion:
        return self.collab.version(self._relative(path), version)

    def version_comments(self, path: str, version: int | None = None) -> list[VersionComment]:
        return self.collab.comments(doc_path=self._relative(path), version=version)

    def add_version_comment(
        self,
        path: str,
        version: int,
        body: str,
        *,
        block_key: str | None = None,
        anchor: str = "",
        actor: dict[str, object] | None = None,
    ) -> VersionComment:
        relative = self._relative(path)
        if not self.can_comment(relative, actor):
            raise PermissionError("commenting is not allowed for this work")
        actor_id, actor_login, actor_role = actor_fields(actor)
        comment = self.collab.add_comment(
            self.work_key_for(relative),
            relative,
            int(version),
            body,
            block_key=block_key,
            anchor=anchor,
            author_id=actor_id,
            author_login=actor_login,
            author_role=actor_role,
        )
        self.collab.record_event(
            self.work_key_for(relative),
            "version_comment_added",
            doc_path=relative,
            version=int(version),
            actor_id=actor_id,
            actor_login=actor_login,
            actor_role=actor_role,
            block_key=block_key,
            payload=str(comment.id),
        )
        return comment

    def work_history(self, work_key: str) -> dict[str, object]:
        work = self.work_by_key(work_key)
        if work is None:
            raise KeyError(work_key)
        versions: list[DocumentVersion] = []
        for path in work.documents:
            versions.extend(self.collab.versions(path))
        versions.sort(key=lambda item: (item.created_at, item.id), reverse=True)
        return {
            "work": work,
            "settings": self.work_settings(work_key),
            "members": self.work_members(work_key),
            "versions": versions,
            "events": self.collab.events(work_key=work_key, limit=300),
            "comments": self.collab.comments(work_key=work_key),
        }

    def collaboration_stats(self) -> dict[str, int]:
        return self.collab.stats()

    # confirmation and impact ------------------------------------------

    def decide_change(
        self,
        change_id: int,
        status: str,
        *,
        actor: dict[str, object] | None = None,
    ) -> tuple[Change, tuple[Impact, ...]]:
        if status == "rejected":
            change, _ = self.reject_change(change_id, actor=actor)
            return change, ()
        change = self.store.decide_change(change_id, status)
        user_id, login, role = actor_fields(actor)
        self.collab.record_event(
            self.work_key_for(change.doc_path),
            f"change_{status}",
            doc_path=change.doc_path,
            version=change.target_version,
            actor_id=user_id,
            actor_login=login,
            actor_role=role,
            block_key=change.block_key,
            payload=change.summary,
        )
        impacts: tuple[Impact, ...] = ()
        if status == "confirmed":
            drafts = self.impacts_for(change)
            created = self.store.add_impacts(change.id, drafts)
            impacts = tuple(self._check_impact(impact) for impact in created)
        return change, impacts

    def reject_change(
        self,
        change_id: int,
        *,
        actor: dict[str, object] | None = None,
    ) -> tuple[Change, bool]:
        """Reject a candidate and restore the affected block when possible.

        The return flag tells the web layer whether the document was actually
        rolled back, so the user is not told that text was restored when the
        block could no longer be found.
        """

        change = self.store.get_change(change_id)
        if change is None:
            raise KeyError(change_id)
        reverted = False
        if change.status == "pending":
            reverted = self._revert_change(change)
        change = self.store.decide_change(change_id, "rejected")
        user_id, login, role = actor_fields(actor)
        self.collab.record_event(
            self.work_key_for(change.doc_path),
            "change_rejected",
            doc_path=change.doc_path,
            version=change.target_version,
            actor_id=user_id,
            actor_login=login,
            actor_role=role,
            block_key=change.block_key,
            payload=change.summary,
        )
        return change, reverted

    def _revert_change(self, change: Change) -> bool:
        document = self.store.get_document(change.doc_path)
        if document is None:
            return False
        parsed = parse_markdown(document.content, change.doc_path)
        block = next((item for item in parsed.blocks if item.key == change.block_key), None)
        if block is None:
            # Backward compatibility with candidates created before block keys
            # became heading-text independent.
            block = next((item for item in parsed.blocks if item.text == change.new_text), None)

        lines = document.content.splitlines()
        raw_old = change.old_source or change.old_text
        replacement = raw_old.splitlines() if raw_old else []
        replaced = False
        if block is not None and change.new_source:
            # A heading plus its new body is stored as one candidate.  Replace
            # the exact source fragment from the heading line onward.
            expected_lines = change.new_source.splitlines()
            start = max(0, block.start_line - 1)
            if lines[start : start + len(expected_lines)] == expected_lines:
                if not replacement and start > 0 and not lines[start - 1].strip():
                    # Remove the blank separator that belonged to the added
                    # section, otherwise rejecting an appended chapter leaves
                    # an extra empty line at the end of the document.
                    del lines[start - 1]
                    start -= 1
                lines[start : start + len(expected_lines)] = replacement
                replaced = True
        if not replaced:
            if block is not None:
                expected_new = change.new_source or change.new_text
                actual_new = block.raw if change.new_source else block.text
                if expected_new and actual_new != expected_new:
                    # The block changed again after this candidate was created;
                    # rolling it back would clobber a newer edit.
                    return False
                if block.kind == "heading" and not change.old_source and change.old_text:
                    # Legacy candidate: old_text is normalised and has no '#'.
                    replacement = [("#" * (block.level or 1)) + " " + change.old_text]
                start = max(0, block.start_line - 1)
                end = max(start, block.end_line)
                lines[start:end] = replacement
            elif raw_old:
                # The block was deleted. Reinsert it after the matching heading, or
                # at the end when the heading itself is gone.
                insert_at = len(lines)
                for item in parsed.blocks:
                    if item.kind == "heading" and " / ".join(item.heading_path) == change.heading_path:
                        insert_at = item.end_line
                lines[insert_at:insert_at] = replacement
            else:
                return False

        new_content = "\n".join(lines)
        if document.content.endswith("\n"):
            new_content += "\n"
        if new_content == document.content:
            return False
        target = self.content_root / document.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(new_content, encoding="utf-8")
        updated = Document(
            path=document.path,
            title=document.title,
            role=document.role,
            content=new_content,
            version=document.version + 1,
            content_hash=content_hash(new_content),
            updated_at=utc_now(),
        )
        self.store.upsert_document(updated)
        return True

    def impacts_for(self, change: Change) -> list[ImpactDraft]:
        work = self.work_for(change.doc_path)
        if work is None:
            return []
        summaries = set(work.summary_documents)
        source_document = self.store.get_document(change.doc_path)
        source_parsed = (
            parse_markdown(source_document.content, change.doc_path)
            if source_document is not None
            else None
        )
        section_key = (
            self._section_key(source_parsed, change.block_key)
            if source_parsed is not None
            else change.block_key
        )

        targets: dict[tuple[str, str | None], str] = {}
        if work.kind == "group" and change.doc_path not in summaries:
            for summary in work.summary_documents:
                if summary != change.doc_path:
                    targets.setdefault((summary, None), "summarizes")

        for edge in self.store.list_edges():
            # An edge may connect two sections of the same monolith.  Only a
            # literal self-loop is useless for impact analysis.
            if (
                edge.source == edge.target
                and (edge.source_block_key or "") == (edge.target_block_key or "")
            ):
                continue
            if edge.source == change.doc_path and self._edge_matches(
                edge.source_block_key, change.block_key, section_key
            ):
                targets.setdefault((edge.target, edge.target_block_key), edge.relation)
            if edge.target == change.doc_path and self._edge_matches(
                edge.target_block_key, change.block_key, section_key
            ):
                targets.setdefault((edge.source, edge.source_block_key), edge.relation)

        severity = change.severity if change.severity in {"low", "medium", "high"} else "medium"
        priority = {"high": 1, "medium": 2, "low": 3}.get(severity, 2)
        drafts: list[ImpactDraft] = []
        for (target, target_block_key), relation in sorted(
            targets.items(), key=lambda item: (item[0][0], item[0][1] or "")
        ):
            is_summary = target in summaries or relation == "summarizes"
            if target_block_key:
                target_heading = self._heading_label(target, target_block_key)
            else:
                target_heading = "Сводка по работе" if is_summary else "Связанный раздел"
            drafts.append(
                ImpactDraft(
                    target_path=target,
                    target_heading=target_heading,
                    target_block_key=target_block_key,
                    relation=relation,
                    reason=(
                        f"Подтверждено изменение в «{change.heading_path}» ({change.doc_path}): "
                        f"{change.summary}"
                    ),
                    recommendation=(
                        "Проверить, нужно ли обновить введение/заключение после изменения."
                        if is_summary
                        else "Проверить связанный раздел и при необходимости обновить его."
                    ),
                    severity=severity,  # type: ignore[arg-type]
                    priority=1 if is_summary and severity == "high" else priority,
                )
            )
        return drafts

    @staticmethod
    def _edge_matches(
        edge_block_key: str | None, change_block_key: str, section_key: str
    ) -> bool:
        if edge_block_key is None:
            return True
        return edge_block_key in {change_block_key, section_key}

    @staticmethod
    def _section_key(parsed, change_block_key: str) -> str:
        """Return the heading block that owns the changed block."""
        target = next((block for block in parsed.blocks if block.key == change_block_key), None)
        if target is None:
            return change_block_key
        if target.kind == "heading":
            return target.key
        if not target.heading_path:
            return target.key
        candidates = [
            block
            for block in parsed.blocks
            if block.kind == "heading"
            and block.ordinal < target.ordinal
            and block.heading_path == target.heading_path
        ]
        return candidates[-1].key if candidates else target.key

    def _heading_label(self, path: str, block_key: str) -> str:
        document = self.store.get_document(path)
        if document is None:
            return "Связанный раздел"
        parsed = parse_markdown(document.content, path)
        block = next((item for item in parsed.blocks if item.key == block_key), None)
        if block is None:
            return "Связанный раздел"
        if block.kind == "heading":
            return block.text
        return block.heading_label

    def resolve_impact(self, impact_id: int, status: str = "resolved") -> Impact:
        return self.store.resolve_impact(impact_id, status)

    def _check_impact(self, impact: Impact) -> Impact:
        source_document = self.store.get_document(impact.source_path)
        source_ok = False
        source_message = "источник не найден"
        if source_document is not None:
            parsed = parse_markdown(source_document.content, source_document.path)
            block = next(
                (item for item in parsed.blocks if item.key == impact.source_block_key),
                None,
            )
            if block is not None:
                source_ok = True
                if source_document.version > impact.source_version:
                    source_message = "источник изменён после создания связи"
                else:
                    source_message = "связь подтверждена"
            else:
                source_message = "раздел источника не найден"

        target_document = self.store.get_document(impact.target_path)
        target_ok = target_document is not None
        target_message = "цель найдена" if target_ok else "документ цели не найден"
        if target_ok and impact.target_block_key:
            parsed_target = parse_markdown(target_document.content, target_document.path)
            target_block = next(
                (item for item in parsed_target.blocks if item.key == impact.target_block_key),
                None,
            )
            if target_block is None:
                target_ok = False
                target_message = "раздел цели не найден"
            else:
                target_message = "раздел цели найден"

        return replace(
            impact,
            source_ok=source_ok,
            source_message=source_message,
            target_ok=target_ok,
            target_message=target_message,
        )

    # read model --------------------------------------------------------

    def list_documents(self) -> list[Document]:
        return self.store.list_documents()

    def get_document(self, path: str) -> Document | None:
        return self.store.get_document(path)

    def docx_templates(self) -> dict[str, DocxTemplate]:
        return load_templates(self.root)

    def export_document_docx(
        self,
        path: str,
        *,
        template_name: str = "gost",
        author: str = "",
    ) -> tuple[bytes, DocxTemplate] | None:
        document = self.store.get_document(path)
        if document is None:
            return None
        templates = self.docx_templates()
        template = templates.get(template_name) or templates.get("gost")
        if template is None:
            return None
        parsed = self.registry.parse(document.path, document.content)
        return export_docx(parsed, template=template, author=author), template

    def save_docx_template(self, template: DocxTemplate) -> Path:
        return save_template(self.root, template)

    def document_graph(self, path: str) -> DocumentGraph | None:
        """Build the entity/relationship graph for one indexed document."""

        document = self.store.get_document(path)
        if document is None:
            return None
        parsed = self.registry.parse(document.path, document.content)
        citations = self.store.list_citations(document.path)
        sources = {source.id: source for source in self.store.list_sources(self.work_key_for(document.path))}
        return build_document_graph(
            parsed,
            document.path,
            title=document.title,
            citations=citations,
            sources=sources,
        )

    # sources and citations ---------------------------------------------

    def list_sources(self, work_key: str | None = None) -> list[Source]:
        return self.store.list_sources(work_key)

    def bibliography_documents(self, work_key: str | None = None) -> list[dict[str, object]]:
        """Return documents where the autoparser sees a bibliography list."""
        found: list[dict[str, object]] = []
        for document in self.store.list_documents():
            key = self.work_key_for(document.path)
            if work_key is not None and key != work_key:
                continue
            parsed = self.registry.parse(document.path, document.content)
            drafts = parse_bibliography(parsed, work_key=key, doc_path=document.path)
            if drafts:
                found.append(
                    {
                        "path": document.path,
                        "work_key": key,
                        "count": len(drafts),
                        "numbers": sorted(draft.number for draft in drafts),
                    }
                )
        return sorted(found, key=lambda item: (str(item["work_key"]), str(item["path"])))
    def source_for_number(self, work_key: str, number: int) -> Source | None:
        candidates = [source for source in self.store.list_sources(work_key) if source.number == number]
        if not candidates:
            return None
        return sorted(candidates, key=lambda item: (item.origin != "manual", item.id))[0]

    def add_source(
        self,
        work_key: str,
        number: int,
        title: str,
        *,
        authors: str = "",
        year: str = "",
        url: str = "",
        doi: str = "",
        note: str = "",
        kind: str = "web",
        doc_path: str = "",
    ) -> Source:
        if number <= 0:
            raise ValueError("source number must be positive")
        if not title.strip():
            raise ValueError("source title must not be empty")
        source = self.store.upsert_source(
            SourceDraft(
                work_key=work_key,
                number=int(number),
                title=title.strip(),
                authors=authors.strip(),
                year=year.strip(),
                url=url.strip(),
                doi=doi.strip(),
                note=note.strip(),
                kind=kind,
                doc_path=doc_path,
                origin="manual",
            )
        )
        self.refresh_sources(work_key)
        return source

    def copy_sources(self, source_ids: Sequence[int], target_work_key: str) -> list[dict[str, object]]:
        """Copy sources into another work's registry without touching the rest."""
        target = self.work_by_key(target_work_key)
        if target is None:
            raise ValueError("target work not found")
        originals: list[Source] = []
        for source_id in source_ids:
            source = self.store.get_source(int(source_id))
            if source is not None:
                originals.append(source)
        if not originals:
            return []
        source_works = {source.work_key for source in originals}
        if len(source_works) != 1:
            raise ValueError("sources must belong to one work")
        source_work = next(iter(source_works))
        if source_work == target_work_key:
            raise ValueError("source and target work are the same")
        used = {source.number for source in self.store.list_sources(target_work_key)}
        next_number = max(used, default=0) + 1
        copied: list[dict[str, object]] = []
        for source in sorted(originals, key=lambda item: item.number):
            number = source.number if source.number not in used else next_number
            while number in used:
                number += 1
            used.add(number)
            next_number = max(next_number, number + 1)
            new_source = self.store.upsert_source(
                SourceDraft(
                    work_key=target_work_key,
                    number=number,
                    title=source.title,
                    authors=source.authors,
                    year=source.year,
                    url=source.url,
                    doi=source.doi,
                    note=source.note,
                    kind=source.kind,
                    doc_path="",
                    origin="copied",
                )
            )
            copied.append(
                {
                    "source_id": new_source.id,
                    "title": new_source.title,
                    "old_number": source.number,
                    "new_number": number,
                }
            )
        self.refresh_sources(target_work_key)
        self.refresh_sources(source_work)
        return copied

    def delete_source(self, source_id: int) -> None:
        source = self.store.get_source(source_id)
        self.store.delete_source(source_id)
        if source is not None:
            self.refresh_sources(source.work_key)

    def refresh_sources(self, work_key: str | None = None) -> None:
        """Re-parse bibliographies, citations and recommendations."""

        documents = self.store.list_documents()
        if work_key is not None:
            documents = [doc for doc in documents if self.work_key_for(doc.path) == work_key]
        work_keys = sorted({self.work_key_for(doc.path) for doc in documents})
        for key in work_keys:
            work_documents = [doc for doc in documents if self.work_key_for(doc.path) == key]
            for document in work_documents:
                parsed = self.registry.parse(document.path, document.content)
                drafts = parse_bibliography(parsed, work_key=key, doc_path=document.path)
                for draft in drafts:
                    self.store.upsert_source(draft)
                self.store.delete_bibliography_sources(
                    document.path,
                    [draft.number for draft in drafts],
                )
            sources = self.store.list_sources(key)
            by_number: dict[int, Source] = {}
            for source in sorted(sources, key=lambda item: (item.origin != "manual", item.id)):
                by_number.setdefault(source.number, source)
            for document in work_documents:
                parsed = self.registry.parse(document.path, document.content)
                citation_drafts: list[CitationDraft] = []
                for draft in parse_citations(parsed, document.path):
                    source = by_number.get(draft.number)
                    citation_drafts.append(
                        replace(
                            draft,
                            source_id=source.id if source is not None else None,
                            status="resolved" if source is not None else "missing",
                        )
                    )
                self.store.replace_citations(document.path, citation_drafts)
            for document in work_documents:
                self._refresh_recommendations(document.path)

    def _refresh_recommendations(self, doc_path: str) -> None:
        citations = self.store.list_citations(doc_path)
        drafts = []
        for citation in citations:
            source = self.store.get_source(citation.source_id) if citation.source_id else None
            drafts.extend(recommendations_for_citation(citation, source))
        self.store.upsert_recommendations(drafts)
        self.store.retire_recommendations(
            doc_path,
            [draft.fingerprint for draft in drafts],
        )

    def document_recommendations(self, path: str) -> list[Recommendation]:
        return self.store.list_recommendations(path, status="open")

    def annotate_document(self, path: str) -> dict[str, object] | None:
        """Render Markdown and attach citation dots with recommendation tooltips."""

        document = self.store.get_document(path)
        if document is None:
            return None
        citations = self.store.list_citations(document.path)
        recommendations = self.store.list_recommendations(document.path, status="open")
        by_citation: dict[int, list[Recommendation]] = {}
        for recommendation in recommendations:
            if recommendation.citation_id is not None:
                by_citation.setdefault(recommendation.citation_id, []).append(recommendation)
        citations_by_block: dict[str, list[Citation]] = {}
        for citation in citations:
            citations_by_block.setdefault(citation.block_key, []).append(citation)

        parsed = self.registry.parse(document.path, document.content)
        lines = document.content.splitlines(keepends=True)
        placeholders: dict[str, str] = {}
        counter = 0
        for block in parsed.blocks:
            related = citations_by_block.get(block.key)
            if not related or block.kind == "code" or is_bibliography_block(block):
                continue
            start = max(block.start_line - 1, 0)
            end = min(block.end_line, len(lines))
            if start >= end:
                continue
            raw = block.raw or block.text
            for citation in related:
                if not citation.anchor or citation.anchor not in raw:
                    continue
                placeholder = f"KONTURCITE{counter}"
                counter += 1
                raw = raw.replace(citation.anchor, placeholder)
                linked = by_citation.get(citation.id, ())
                tooltip = " ".join(item.message for item in linked)
                if not tooltip:
                    tooltip = (
                        f"Источник [{citation.number}] найден."
                        if citation.status == "resolved"
                        else f"Источник [{citation.number}] пока не добавлен."
                    )
                classes = "cite-dot cite-ok" if citation.status == "resolved" else "cite-dot cite-missing"
                placeholders[placeholder] = (
                    f'<span class="{classes}" title="{html.escape(tooltip)}" '
                    f'data-citation="{citation.number}">{html.escape(citation.anchor)}</span>'
                )
            replacement = raw.split("\n")
            expected = end - start
            if len(replacement) < expected:
                replacement.extend([""] * (expected - len(replacement)))
            elif len(replacement) > expected:
                replacement = replacement[:expected]
            had_trailing_newline = lines[end - 1].endswith("\n")
            lines[start:end] = [
                line
                + (
                    "\n"
                    if not line.endswith("\n")
                    and (index < len(replacement) - 1 or had_trailing_newline)
                    else ""
                )
                for index, line in enumerate(replacement)
            ]

        rendered = self.registry.render(document.path, "".join(lines))
        for placeholder, marker in placeholders.items():
            rendered = rendered.replace(placeholder, marker)
        return {
            "document": document,
            "html": rendered,
            "citations": citations,
            "recommendations": recommendations,
            "missing": sum(1 for citation in citations if citation.status == "missing"),
        }

    # review modes ------------------------------------------------------

    def required_roles(self, work_key: str | None = None) -> tuple[str, ...]:
        if self.local_mode:
            return ("author",)
        if work_key is not None and self.work_members(work_key):
            settings = self.work_settings(work_key)
            if settings.mode == "approval":
                return ("mentor",)
            if settings.mode in {"solo", "advisory"}:
                return ("author",)
        mode = self.config.review_mode
        if mode == "mentor":
            return ("mentor",)
        if mode == "both":
            return ("author", "mentor")
        return ("author",)

    def reviews_for(self, change_id: int) -> list[ChangeReview]:
        return self.store.list_reviews(change_id)

    def review_change(
        self,
        change_id: int,
        reviewer_role: str,
        decision: str,
        comment: str = "",
        *,
        actor: dict[str, object] | None = None,
    ) -> Change:
        change = self.store.get_change(change_id)
        if change is None:
            raise KeyError(f"change {change_id} not found")
        work_key = self.work_key_for(change.doc_path)
        required = self.required_roles(work_key)
        if reviewer_role not in required:
            raise ValueError(
                f"role {reviewer_role!r} cannot review work in mode {self.work_settings(work_key).mode!r}"
            )
        if decision not in {"approve", "reject"}:
            raise ValueError("decision must be 'approve' or 'reject'")
        self.store.add_review(change_id, reviewer_role, decision, comment)
        actor_id, actor_login, actor_role = actor_fields(actor)
        self.collab.record_event(
            work_key,
            "change_reviewed",
            doc_path=change.doc_path,
            version=change.target_version,
            actor_id=actor_id,
            actor_login=actor_login,
            actor_role=actor_role,
            block_key=change.block_key,
            payload=f"{reviewer_role}:{decision}",
        )
        reviews = {review.reviewer_role: review.decision for review in self.store.list_reviews(change_id)}
        if any(value == "reject" for value in reviews.values()):
            return self.reject_change(change_id, actor=actor)[0]
        if required and all(reviews.get(role) == "approve" for role in required):
            return self.decide_change(change_id, "confirmed", actor=actor)[0]
        change = self.store.get_change(change_id)
        if change is None:
            raise KeyError(f"change {change_id} not found")
        return change

    def save_config(self, config: ProjectConfig) -> None:
        self.config = config
        path = self.root / ".kontur" / "config.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "content_dir": config.content_dir,
            "summary_documents": list(config.summary_documents),
            "edges": [
                {
                    "source": edge.source,
                    "target": edge.target,
                    "relation": edge.relation,
                    "source_block_key": edge.source_block_key,
                    "target_block_key": edge.target_block_key,
                }
                for edge in config.edges
            ],
            "review_mode": config.review_mode,
            "mentor_name": config.mentor_name,
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        journal = path.with_name("config_journal.jsonl")
        entry = {
            "at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "config_sha256": hashlib.sha256(
                json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
            ).hexdigest(),
            "review_mode": config.review_mode,
            "mentor_name": config.mentor_name,
            "summary_documents": list(config.summary_documents),
            "edges": len(config.edges),
        }
        with journal.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")

    def list_changes(self, *, status: str | None = None, limit: int = 200) -> list[Change]:
        return self.store.list_changes(status=status, limit=limit)

    def list_impacts(self, *, status: str | None = None) -> list[Impact]:
        return [self._check_impact(impact) for impact in self.store.list_impacts(status=status)]

    def summary_documents(self, work_key: str | None = None) -> list[str]:
        if work_key is not None:
            work = self.work_by_key(work_key)
            return list(work.summary_documents) if work is not None else []
        explicit = [path for path in self.config.summary_documents if self.store.get_document(path)]
        if explicit:
            return explicit
        return [
            document.path
            for document in self.store.list_documents()
            if document.role == "summary"
            or Path(document.path).name.lower() in SUMMARY_NAMES
        ]

    def refresh_edges(self) -> list[DependencyEdge]:
        documents = self.store.list_documents()
        edges: list[DependencyEdge] = list(self.config.edges)
        existing = {
            (edge.source, edge.source_block_key, edge.target, edge.target_block_key, edge.relation)
            for edge in edges
        }

        def add(edge: DependencyEdge) -> None:
            key = (
                edge.source,
                edge.source_block_key,
                edge.target,
                edge.target_block_key,
                edge.relation,
            )
            if key not in existing:
                edges.append(edge)
                existing.add(key)

        for work in self.list_works():
            if work.kind == "group":
                summaries = set(work.summary_documents)
                for summary in sorted(summaries):
                    for path in work.documents:
                        if path == summary or path in summaries:
                            continue
                        add(DependencyEdge(source=summary, target=path, relation="summarizes"))
            for path in work.documents:
                for edge in self._internal_edges(path):
                    add(edge)

        self.store.replace_edges(edges)
        return edges

    def _internal_edges(self, path: str) -> list[DependencyEdge]:
        """Auto edges intro/conclusion -> body sections inside one monolith."""
        document = self.store.get_document(path)
        if document is None:
            return []
        parsed = parse_markdown(document.content, path)
        headings = [block for block in parsed.headings if block.level == 1]
        if len(headings) < 2:
            return []
        intro = next(
            (block for block in headings if self._normalise_heading(block.text) in INTRO_HEADINGS),
            None,
        )
        conclusion = next(
            (
                block
                for block in headings
                if self._normalise_heading(block.text) in CONCLUSION_HEADINGS
            ),
            None,
        )
        if intro is None or conclusion is None:
            return []
        body = [block for block in headings if block.key not in {intro.key, conclusion.key}]
        result: list[DependencyEdge] = []
        for block in body:
            result.append(
                DependencyEdge(
                    source=path,
                    source_block_key=intro.key,
                    target=path,
                    target_block_key=block.key,
                    relation="summarizes",
                )
            )
            result.append(
                DependencyEdge(
                    source=path,
                    source_block_key=conclusion.key,
                    target=path,
                    target_block_key=block.key,
                    relation="summarizes",
                )
            )
        return result

    @staticmethod
    def _normalise_heading(text: str) -> str:
        return text.strip().strip(" .:—-").lower()

    def stats(self) -> dict[str, int]:
        stats = {
            "documents": self.store.count_documents(),
            "works": len(self.list_works()),
            "pending_changes": self.store.count_changes("pending"),
            "confirmed_changes": self.store.count_changes("confirmed"),
            "open_impacts": len(self.store.list_impacts(status="open")),
        }
        stats.update(self.collab.stats())
        return stats


def load_project_config(root: str | Path) -> ProjectConfig:
    path = Path(root) / ".kontur" / "config.json"
    if not path.exists():
        return ProjectConfig()
    data = json.loads(path.read_text(encoding="utf-8"))
    content_dir = str(data.get("content_dir", "documents"))
    review_mode = str(data.get("review_mode", "author"))
    if review_mode not in {"author", "mentor", "both"}:
        review_mode = "author"
    summary_documents = tuple(str(item) for item in data.get("summary_documents", ()))
    edges = tuple(
        DependencyEdge(
            source=str(item["source"]),
            target=str(item["target"]),
            relation=str(item.get("relation", "summarizes")),
            source_block_key=item.get("source_block_key"),
            target_block_key=item.get("target_block_key"),
        )
        for item in data.get("edges", ())
        if item.get("source") and item.get("target")
    )
    return ProjectConfig(
        content_dir=content_dir,
        summary_documents=summary_documents,
        edges=edges,
        review_mode=review_mode,
        mentor_name=str(data.get("mentor_name", "")),
    )


def detect_summary_documents(documents: Sequence[Document]) -> list[str]:
    return [
        document.path
        for document in documents
        if Path(document.path).name.lower() in SUMMARY_NAMES
    ]
