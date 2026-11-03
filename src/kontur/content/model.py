"""Domain model for the content layer.

The content layer is deliberately separate from the Git/OCEL pipeline.  A
document is parsed into stable text blocks; a change is a *candidate* semantic
change that a human must confirm before it can create impacts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

ChangeType = Literal[
    "cosmetic",
    "clarification",
    "claim_changed",
    "result_changed",
    "scope_changed",
    "terminology_changed",
    "structural",
]
Severity = Literal["low", "medium", "high"]
ChangeStatus = Literal["pending", "confirmed", "rejected"]
ImpactStatus = Literal["open", "resolved", "dismissed"]
DocumentRole = Literal["summary", "body"]
WorkKind = Literal["group", "monolith"]
ReviewMode = Literal["author", "mentor", "both"]
SupervisionMode = Literal["solo", "advisory", "approval"]
MemberRole = Literal["author", "supervisor"]
CitationStatus = Literal["resolved", "missing"]
RecommendationStatus = Literal["open", "resolved", "dismissed"]

CHANGE_TYPES: tuple[str, ...] = (
    "cosmetic",
    "clarification",
    "claim_changed",
    "result_changed",
    "scope_changed",
    "terminology_changed",
    "structural",
)
SEVERITIES: tuple[str, ...] = ("low", "medium", "high")
CHANGE_STATUSES: tuple[str, ...] = ("pending", "confirmed", "rejected", "superseded")
IMPACT_STATUSES: tuple[str, ...] = ("open", "resolved", "dismissed")

CHANGE_TYPE_LABELS: dict[str, str] = {
    "cosmetic": "Косметическая правка",
    "clarification": "Уточнение",
    "claim_changed": "Изменено утверждение",
    "result_changed": "Изменён результат",
    "scope_changed": "Изменена область/условия",
    "terminology_changed": "Изменена терминология",
    "structural": "Структурное изменение",
}

SEVERITY_LABELS: dict[str, str] = {
    "low": "низкая",
    "medium": "средняя",
    "high": "высокая",
}

WORK_KIND_LABELS: dict[str, str] = {
    "group": "Папка-группа",
    "monolith": "Монолит",
}

REVIEW_MODE_LABELS: dict[str, str] = {
    "author": "Подтверждает автор",
    "mentor": "Подтверждает наставник",
    "both": "Автор и наставник",
}

SUPERVISION_MODE_LABELS: dict[str, str] = {
    "solo": "Самостоятельно",
    "advisory": "Сопровождение",
    "approval": "С подтверждением руководителя",
}

MEMBER_ROLE_LABELS: dict[str, str] = {
    "author": "Автор",
    "supervisor": "Смотрящий",
}

PERMISSION_LABELS: dict[str, str] = {
    "comment": "комментировать",
    "edit": "редактировать",
}

SOURCE_KIND_LABELS: dict[str, str] = {
    "web": "Интернет-источник",
    "book": "Книга / статья",
    "document": "Документ",
}

CITATION_STATUS_LABELS: dict[str, str] = {
    "resolved": "источник найден",
    "missing": "источник не найден",
}

RECOMMENDATION_KIND_LABELS: dict[str, str] = {
    "missing_source": "Добавить источник",
    "check_source": "Проверить источник",
    "source_added": "Источник добавлен",
}

STATUS_LABELS: dict[str, str] = {
    "pending": "на подтверждении",
    "confirmed": "подтверждено",
    "rejected": "отклонено",
    "superseded": "устарело",
    "open": "открыто",
    "resolved": "закрыто",
    "dismissed": "отклонено",
}


@dataclass(frozen=True, slots=True)
class Block:
    """One structural unit of a document."""

    key: str
    kind: str
    text: str
    heading_path: tuple[str, ...]
    ordinal: int
    start_line: int
    end_line: int
    level: int | None = None
    raw: str = ""

    @property
    def heading_label(self) -> str:
        return " / ".join(self.heading_path) if self.heading_path else "Без заголовка"


@dataclass(frozen=True, slots=True)
class ParsedDocument:
    title: str
    blocks: tuple[Block, ...]
    headings: tuple[Block, ...]

    @property
    def outline(self) -> tuple[Block, ...]:
        return self.headings


@dataclass(frozen=True, slots=True)
class DocumentTypeInfo:
    """A registered document type, used by the web layer for file filters."""

    name: str
    extensions: tuple[str, ...]
    editor: str = "markdown"


@dataclass(frozen=True, slots=True)
class Document:
    path: str
    title: str
    role: DocumentRole
    content: str
    version: int
    content_hash: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class ChangeDraft:
    doc_path: str
    block_key: str
    heading_path: str
    change_type: ChangeType
    severity: Severity
    summary: str
    old_text: str
    new_text: str
    confidence: float
    old_source: str = ""
    new_source: str = ""


@dataclass(frozen=True, slots=True)
class Change:
    id: int
    doc_path: str
    block_key: str
    heading_path: str
    change_type: str
    severity: str
    summary: str
    old_text: str
    new_text: str
    confidence: float
    status: ChangeStatus
    source_version: int
    target_version: int
    created_at: str
    decided_at: str | None = None
    old_source: str = ""
    new_source: str = ""

    @property
    def type_label(self) -> str:
        return CHANGE_TYPE_LABELS.get(self.change_type, self.change_type)

    @property
    def severity_label(self) -> str:
        return SEVERITY_LABELS.get(self.severity, self.severity)

    @property
    def status_label(self) -> str:
        return STATUS_LABELS.get(self.status, self.status)


@dataclass(frozen=True, slots=True)
class Impact:
    id: int
    change_id: int
    target_path: str
    target_heading: str
    relation: str
    reason: str
    recommendation: str
    severity: str
    priority: int
    status: ImpactStatus
    created_at: str
    resolved_at: str | None = None
    source_path: str = ""
    source_block_key: str | None = None
    source_heading: str = ""
    source_version: int = 0
    target_block_key: str | None = None
    source_ok: bool = True
    source_message: str = ""
    target_ok: bool = True
    target_message: str = ""

    @property
    def severity_label(self) -> str:
        return SEVERITY_LABELS.get(self.severity, self.severity)

    @property
    def status_label(self) -> str:
        return STATUS_LABELS.get(self.status, self.status)


@dataclass(frozen=True, slots=True)
class ImpactDraft:
    target_path: str
    target_heading: str
    relation: str
    reason: str
    recommendation: str
    severity: Severity
    priority: int
    target_block_key: str | None = None


@dataclass(frozen=True, slots=True)
class AgentMessage:
    id: int
    run_id: str
    agent: str
    role: str
    kind: str
    message: str
    created_at: str


@dataclass(frozen=True, slots=True)
class AgentMessageDraft:
    agent: str
    role: str
    kind: str
    message: str


@dataclass(frozen=True, slots=True)
class AgentRunResult:
    run_id: str
    messages: tuple[AgentMessageDraft, ...]
    summary: str


@dataclass(frozen=True, slots=True)
class ScanResult:
    indexed: int = 0
    updated: int = 0
    unchanged: int = 0
    changes: tuple[Change, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class SaveResult:
    document: Document
    changes: tuple[Change, ...]
    created: bool = False


@dataclass(frozen=True, slots=True)
class DependencyEdge:
    source: str
    target: str
    relation: str = "summarizes"
    source_block_key: str | None = None
    target_block_key: str | None = None


@dataclass(frozen=True, slots=True)
class Work:
    """A derived grouping of documents: a folder-group or a monolith file."""

    key: str
    title: str
    kind: WorkKind
    root: str
    documents: tuple[str, ...]
    summary_documents: tuple[str, ...]

    @property
    def kind_label(self) -> str:
        return WORK_KIND_LABELS.get(self.kind, self.kind)

    @property
    def document_count(self) -> int:
        return len(self.documents)


@dataclass(frozen=True, slots=True)
class Source:
    id: int
    work_key: str
    number: int
    kind: str
    title: str
    authors: str
    year: str
    url: str
    doi: str
    note: str
    doc_path: str
    raw: str
    origin: str
    created_at: str

    @property
    def kind_label(self) -> str:
        return SOURCE_KIND_LABELS.get(self.kind, self.kind)


@dataclass(frozen=True, slots=True)
class SourceDraft:
    work_key: str
    number: int
    title: str
    authors: str = ""
    year: str = ""
    url: str = ""
    doi: str = ""
    note: str = ""
    kind: str = "web"
    doc_path: str = ""
    raw: str = ""
    origin: str = "bibliography"


@dataclass(frozen=True, slots=True)
class Citation:
    id: int
    doc_path: str
    block_key: str
    number: int
    source_id: int | None
    status: str
    context: str
    anchor: str
    created_at: str

    @property
    def status_label(self) -> str:
        return CITATION_STATUS_LABELS.get(self.status, self.status)


@dataclass(frozen=True, slots=True)
class CitationDraft:
    doc_path: str
    block_key: str
    number: int
    context: str
    anchor: str
    source_id: int | None = None
    status: str = "missing"


@dataclass(frozen=True, slots=True)
class Recommendation:
    id: int
    doc_path: str
    block_key: str
    kind: str
    message: str
    severity: str
    status: RecommendationStatus
    anchor: str
    citation_id: int | None
    fingerprint: str
    created_at: str
    resolved_at: str | None = None

    @property
    def kind_label(self) -> str:
        return RECOMMENDATION_KIND_LABELS.get(self.kind, self.kind)

    @property
    def severity_label(self) -> str:
        return SEVERITY_LABELS.get(self.severity, self.severity)


@dataclass(frozen=True, slots=True)
class RecommendationDraft:
    doc_path: str
    block_key: str
    kind: str
    message: str
    severity: str
    anchor: str
    citation_id: int | None
    fingerprint: str


@dataclass(frozen=True, slots=True)
class ChangeReview:
    change_id: int
    reviewer_role: str
    decision: str
    comment: str
    created_at: str


@dataclass(frozen=True, slots=True)
class ProjectConfig:
    content_dir: str = "documents"
    summary_documents: tuple[str, ...] = ()
    edges: tuple[DependencyEdge, ...] = ()
    review_mode: ReviewMode = "author"
    mentor_name: str = ""


@dataclass(frozen=True, slots=True)
class WorkMember:
    """A user invited to a work: its author or one of several supervisors."""

    id: int
    work_key: str
    user_id: int
    login: str
    role: MemberRole
    permissions: tuple[str, ...]
    status: str
    added_by: int
    created_at: str
    revoked_at: str | None = None

    @property
    def role_label(self) -> str:
        return MEMBER_ROLE_LABELS.get(self.role, self.role)

    @property
    def permission_labels(self) -> tuple[str, ...]:
        return tuple(PERMISSION_LABELS.get(value, value) for value in self.permissions)

    @property
    def can_comment(self) -> bool:
        return "comment" in self.permissions

    @property
    def can_edit(self) -> bool:
        return "edit" in self.permissions


@dataclass(frozen=True, slots=True)
class WorkSettings:
    work_key: str
    mode: SupervisionMode
    updated_by: str
    updated_at: str

    @property
    def mode_label(self) -> str:
        return SUPERVISION_MODE_LABELS.get(self.mode, self.mode)

    @property
    def approval_required(self) -> bool:
        return self.mode == "approval"


@dataclass(frozen=True, slots=True)
class DocumentVersion:
    id: int
    doc_path: str
    version: int
    content: str
    content_hash: str
    author_id: int
    author_login: str
    actor_role: str
    parent_version: int
    created_at: str


@dataclass(frozen=True, slots=True)
class ContentEvent:
    id: int
    work_key: str
    doc_path: str | None
    version: int | None
    actor_id: int
    actor_login: str
    actor_role: str
    event_type: str
    block_key: str | None
    payload: str
    created_at: str


@dataclass(frozen=True, slots=True)
class VersionComment:
    id: int
    work_key: str
    doc_path: str
    version: int
    block_key: str | None
    anchor: str
    author_id: int
    author_login: str
    author_role: str
    body: str
    status: str
    created_at: str
    resolved_at: str | None = None

    @property
    def status_label(self) -> str:
        return "закрыт" if self.status == "resolved" else "открыт"
