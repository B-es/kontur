"""Application service for the content layer.

The service owns the workflow that the thesis needs to demonstrate:

    scan/save -> candidate semantic changes -> human confirms -> impacts

No impact is created before a human confirms that a real semantic change
occurred.  Agents only read confirmed changes and open impacts.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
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

    # confirmation and impact ------------------------------------------

    def decide_change(self, change_id: int, status: str) -> tuple[Change, tuple[Impact, ...]]:
        if status == "rejected":
            change, _ = self.reject_change(change_id)
            return change, ()
        change = self.store.decide_change(change_id, status)
        impacts: tuple[Impact, ...] = ()
        if status == "confirmed":
            drafts = self.impacts_for(change)
            impacts = tuple(self.store.add_impacts(change.id, drafts))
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
        replacement = change.old_text.splitlines() if change.old_text else []
        if block is not None:
            if change.new_text and block.text != change.new_text:
                # The block changed again after this candidate was created;
                # rolling it back would clobber a newer edit.
                return False
            if block.kind == "heading" and change.old_text:
                replacement = [("#" * (block.level or 1)) + " " + change.old_text]
            start = max(0, block.start_line - 1)
            end = max(start, block.end_line)
            lines[start:end] = replacement
        elif change.old_text:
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
        summaries = self.summary_documents()
        targets: dict[str, str] = {}
        changed_is_summary = change.doc_path in summaries
        if not changed_is_summary:
            for summary in summaries:
                if summary != change.doc_path:
                    targets.setdefault(summary, "summarizes")
        for edge in self.store.list_edges():
            if edge.target == change.doc_path and edge.source != change.doc_path:
                targets.setdefault(edge.source, edge.relation)
            if changed_is_summary and edge.source == change.doc_path and edge.target != change.doc_path:
                targets.setdefault(edge.target, edge.relation)

        severity = change.severity if change.severity in {"low", "medium", "high"} else "medium"
        priority = {"high": 1, "medium": 2, "low": 3}.get(severity, 2)
        drafts: list[ImpactDraft] = []
        for target, relation in sorted(targets.items()):
            is_summary = target in summaries
            drafts.append(
                ImpactDraft(
                    target_path=target,
                    target_heading="Сводка по работе" if is_summary else "Связанный раздел",
                    relation=relation,
                    reason=(
                        f"Подтверждено изменение в «{change.heading_path}» ({change.doc_path}): "
                        f"{change.summary}"
                    ),
                    recommendation=(
                        "Проверить, нужно ли обновить введение/сводку после изменения."
                        if is_summary
                        else "Проверить связанный раздел и при необходимости обновить его."
                    ),
                    severity=severity,  # type: ignore[arg-type]
                    priority=1 if is_summary and severity == "high" else priority,
                )
            )
        return drafts

    def resolve_impact(self, impact_id: int, status: str = "resolved") -> Impact:
        return self.store.resolve_impact(impact_id, status)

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
        return self.store.list_impacts(status=status)

    def summary_documents(self) -> list[str]:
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
        summaries = set(self.summary_documents())
        documents = self.store.list_documents()
        edges: list[DependencyEdge] = list(self.config.edges)
        existing = {(edge.source, edge.target, edge.relation) for edge in edges}
        for summary in sorted(summaries):
            for document in documents:
                if document.path == summary or document.path in summaries:
                    continue
                key = (summary, document.path, "summarizes")
                if key not in existing:
                    edges.append(DependencyEdge(source=summary, target=document.path, relation="summarizes"))
                    existing.add(key)
        self.store.replace_edges(edges)
        return edges

    def stats(self) -> dict[str, int]:
        return {
            "documents": self.store.count_documents(),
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
