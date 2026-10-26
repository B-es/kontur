"""Application service for the content layer.

The service owns the workflow that the thesis needs to demonstrate:

    scan/save -> candidate semantic changes -> human confirms -> impacts

No impact is created before a human confirms that a real semantic change
occurred.  Agents only read confirmed changes and open impacts.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import replace
from pathlib import Path

from .diff import SemanticAnalyzer, create_semantic_analyzer, diff_document
from .graph import DocumentGraph, build_document_graph
from .model import (
    Change,
    ChangeDraft,
    DependencyEdge,
    Document,
    Impact,
    ImpactDraft,
    ProjectConfig,
    ScanResult,
    SaveResult,
    Work,
)
from .parser import parse_markdown
from .registry import DEFAULT_REGISTRY, DocumentTypeRegistry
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
    ) -> None:
        self.root = Path(root).resolve()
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

    # indexing ----------------------------------------------------------

    def scan(self) -> ScanResult:
        indexed = updated = unchanged = 0
        all_changes: list[Change] = []
        for path in self._iter_document_paths():
            relative = self._relative(path)
            content = path.read_text(encoding="utf-8")
            parsed = self.registry.parse(relative, content)
            role = self._role_for(relative)
            digest = content_hash(content)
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
            self.store.supersede_pending_changes(relative, document.version)
            all_changes.extend(
                self.store.add_changes(
                    drafts,
                    source_version=existing.version,
                    target_version=document.version,
                )
            )
            updated += 1
        self.refresh_edges()
        return ScanResult(
            indexed=indexed,
            updated=updated,
            unchanged=unchanged,
            changes=tuple(all_changes),
        )

    def save_document(self, path: str | Path, content: str) -> SaveResult:
        relative = self._relative(path)
        if not self.registry.supports(relative):
            raise ValueError(f"unsupported document type: {relative}")
        parsed = self.registry.parse(relative, content)
        digest = content_hash(content)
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

    def create_work(self, title: str, kind: str) -> Work:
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
            self.save_document(path, "# Введение\n\n")
        else:
            stem = clean
            suffix = 2
            while (self.content_root / f"{stem}.md").exists():
                stem = f"{clean} {suffix}"
                suffix += 1
            path = f"{stem}.md"
            self.save_document(path, f"# {clean}\n\n")
        work = self.work_by_key(self.work_key_for(path))
        if work is None:  # pragma: no cover - defensive
            raise RuntimeError("work was not created")
        return work

    # confirmation and impact ------------------------------------------

    def decide_change(self, change_id: int, status: str) -> tuple[Change, tuple[Impact, ...]]:
        if status == "rejected":
            change, _ = self.reject_change(change_id)
            return change, ()
        change = self.store.decide_change(change_id, status)
        impacts: tuple[Impact, ...] = ()
        if status == "confirmed":
            drafts = self.impacts_for(change)
            created = self.store.add_impacts(change.id, drafts)
            impacts = tuple(self._check_impact(impact) for impact in created)
        return change, impacts

    def reject_change(self, change_id: int) -> tuple[Change, bool]:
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

    def document_graph(self, path: str) -> DocumentGraph | None:
        """Build the entity/relationship graph for one indexed document."""

        document = self.store.get_document(path)
        if document is None:
            return None
        parsed = self.registry.parse(document.path, document.content)
        return build_document_graph(parsed, document.path, title=document.title)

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
        return {
            "documents": self.store.count_documents(),
            "works": len(self.list_works()),
            "pending_changes": self.store.count_changes("pending"),
            "confirmed_changes": self.store.count_changes("confirmed"),
            "open_impacts": len(self.store.list_impacts(status="open")),
        }


def load_project_config(root: str | Path) -> ProjectConfig:
    path = Path(root) / ".kontur" / "config.json"
    if not path.exists():
        return ProjectConfig()
    data = json.loads(path.read_text(encoding="utf-8"))
    content_dir = str(data.get("content_dir", "documents"))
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
    )


def detect_summary_documents(documents: Sequence[Document]) -> list[str]:
    return [
        document.path
        for document in documents
        if Path(document.path).name.lower() in SUMMARY_NAMES
    ]
