"""Document type registry.

The first implementation supports Markdown only, but every consumer depends on
this registry rather than on a hard-coded ``.md`` check.  Adding reStructuredText,
LaTeX or plain text later means registering one more type.
"""

from __future__ import annotations

import hashlib
import html
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .model import DocumentTypeInfo, ParsedDocument
from .parser import parse_markdown


class DocumentType(Protocol):
    name: str
    extensions: tuple[str, ...]
    editor: str
    binary: bool

    def parse(self, path: str | Path, content: str) -> ParsedDocument: ...

    def render(self, content: str) -> str: ...


@dataclass(frozen=True, slots=True)
class MarkdownDocumentType:
    name: str = "markdown"
    extensions: tuple[str, ...] = (".md", ".markdown")
    editor: str = "markdown"
    binary: bool = False

    def read(self, path: str | Path) -> str:
        return Path(path).read_text(encoding="utf-8")

    def parse(self, path: str | Path, content: str) -> ParsedDocument:
        return parse_markdown(content, path)

    def render(self, content: str) -> str:
        try:
            from markdown_it import MarkdownIt
        except ImportError:  # pragma: no cover - web extra is absent
            return f"<pre>{html.escape(content)}</pre>"
        md = MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False})
        return md.render(content)


@dataclass(frozen=True, slots=True)
class PlainTextDocumentType:
    """Example extension used by tests and by future non-Markdown documents."""

    name: str = "plain"
    extensions: tuple[str, ...] = (".txt",)
    editor: str = "plain"
    binary: bool = False

    def read(self, path: str | Path) -> str:
        return Path(path).read_text(encoding="utf-8")

    def parse(self, path: str | Path, content: str) -> ParsedDocument:
        blocks = []
        title = Path(path).stem
        for index, line in enumerate(content.splitlines(), start=1):
            if not line.strip():
                continue
            from .model import Block

            blocks.append(
                Block(
                    key=f"paragraph||{index}",
                    kind="paragraph",
                    text=line.strip(),
                    heading_path=(),
                    ordinal=index - 1,
                    start_line=index,
                    end_line=index,
                )
            )
        return ParsedDocument(title=title, blocks=tuple(blocks), headings=())

    def render(self, content: str) -> str:
        return f"<pre>{html.escape(content)}</pre>"


class DocumentTypeRegistry:
    def __init__(self) -> None:
        self._types: dict[str, DocumentType] = {}

    def register(self, document_type: DocumentType) -> None:
        for extension in document_type.extensions:
            self._types[extension.lower()] = document_type

    def for_path(self, path: str | Path) -> DocumentType | None:
        suffix = Path(path).suffix.lower()
        return self._types.get(suffix)

    def parse(self, path: str | Path, content: str) -> ParsedDocument:
        document_type = self.for_path(path)
        if document_type is None:
            raise ValueError(f"unsupported document type: {path}")
        return document_type.parse(path, content)

    def read(self, path: str | Path) -> str:
        document_type = self.for_path(path)
        if document_type is None:
            raise ValueError(f"unsupported document type: {path}")
        reader = getattr(document_type, "read", None)
        if reader is not None:
            return reader(path)
        return Path(path).read_text(encoding="utf-8")

    def digest(self, path: str | Path, content: str) -> str:
        document_type = self.for_path(path)
        if document_type is not None and getattr(document_type, "binary", False):
            return hashlib.sha256(Path(path).read_bytes()).hexdigest()
        return hashlib.sha256(content.encode("utf-8")).hexdigest()

    def editable(self, path: str | Path) -> bool:
        return self.editor_for(path) != "readonly"

    def render(self, path: str | Path, content: str) -> str:
        document_type = self.for_path(path)
        if document_type is None:
            raise ValueError(f"unsupported document type: {path}")
        return document_type.render(content)

    def supports(self, path: str | Path) -> bool:
        return self.for_path(path) is not None

    def extensions(self) -> tuple[str, ...]:
        return tuple(sorted(self._types))

    def describe(self) -> tuple[DocumentTypeInfo, ...]:
        seen: dict[str, DocumentTypeInfo] = {}
        for document_type in self._types.values():
            seen[document_type.name] = DocumentTypeInfo(
                name=document_type.name,
                extensions=document_type.extensions,
                editor=document_type.editor,
            )
        return tuple(seen.values())

    def editor_for(self, path: str | Path) -> str:
        document_type = self.for_path(path)
        return document_type.editor if document_type else "plain"


DEFAULT_REGISTRY = DocumentTypeRegistry()
DEFAULT_REGISTRY.register(MarkdownDocumentType())
try:
    from .docx import DocxDocumentType

    DEFAULT_REGISTRY.register(DocxDocumentType())
except Exception:  # pragma: no cover - optional adapter must never break core
    pass


def register_document_type(document_type: DocumentType) -> None:
    """Register an additional type globally (extension point for plugins)."""

    DEFAULT_REGISTRY.register(document_type)
