"""A small, dependency-light Markdown block parser.

The parser is intentionally structural rather than a full CommonMark AST: the
content layer needs stable block identities for diffing, not perfect rendering.
Rendering is delegated to ``markdown-it-py`` in :mod:`kontur.content.registry`.
"""

from __future__ import annotations

import re
from pathlib import Path

from .model import Block, ParsedDocument

HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})(.*)$")
LIST_RE = re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])[ \t]+")
QUOTE_RE = re.compile(r"^[ \t]*>[ \t]?(.*)$")
TABLE_RE = re.compile(r"^[ \t]*\|?.+\|.+$")
SEPARATOR_RE = re.compile(r"^[ \t]*\|?[ \t:|-]+\|?[ \t]*$")
FM_RE = re.compile(r"^---[ \t]*$")


def _normalise_inline(text: str) -> str:
    return " ".join(part.strip() for part in text.splitlines()).strip()


def _front_matter(lines: list[str]) -> tuple[dict[str, str], int]:
    if not lines or not FM_RE.match(lines[0]):
        return {}, 0
    for index in range(1, len(lines)):
        if FM_RE.match(lines[index]):
            meta: dict[str, str] = {}
            for line in lines[1:index]:
                if ":" in line:
                    key, value = line.split(":", 1)
                    meta[key.strip().lower()] = value.strip().strip("'\"")
            return meta, index + 1
    return {}, 0


def parse_markdown(content: str, path: str | Path = "document.md") -> ParsedDocument:
    """Split Markdown into heading, paragraph, list, quote, code and table blocks."""

    lines = content.splitlines()
    meta, start = _front_matter(lines)
    blocks: list[Block] = []
    headings: list[Block] = []
    # (heading level, stable section id, heading text)
    stack: list[tuple[int, int, str]] = []
    counters: dict[tuple[str, int], int] = {}
    next_section_id = 1
    ordinal = 0
    title = meta.get("title", "")

    def current_section_id() -> int:
        return stack[-1][1] if stack else 0

    def heading_path() -> tuple[str, ...]:
        return tuple(text for _, _, text in stack)

    def add(
        kind: str,
        text: str,
        *,
        start_line: int,
        end_line: int,
        level: int | None = None,
        path_override: tuple[str, ...] | None = None,
        section_id: int | None = None,
        raw: str | None = None,
    ) -> Block:
        nonlocal ordinal
        path_value = heading_path() if path_override is None else path_override
        owner = current_section_id() if section_id is None else section_id
        counter_key = (kind, owner)
        counters[counter_key] = counters.get(counter_key, 0) + 1
        # Keys deliberately do not contain heading text: renaming a heading must
        # not turn every block below it into an unrelated added/deleted block.
        key = f"{kind}|{owner}|{counters[counter_key]}"
        raw_value = (
            raw
            if raw is not None
            else "\n".join(lines[max(0, start_line - 1) : end_line])
        )
        block = Block(
            key=key,
            kind=kind,
            text=text,
            heading_path=path_value,
            ordinal=ordinal,
            start_line=start_line,
            end_line=end_line,
            level=level,
            raw=raw_value,
        )
        ordinal += 1
        blocks.append(block)
        if kind == "heading":
            headings.append(block)
        return block

    i = start
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        if FM_RE.match(line) and i == start:
            # A second front-matter delimiter without a proper block.
            i += 1
            continue

        if stripped in {"---", "***", "___"}:
            i += 1
            continue

        heading_match = HEADING_RE.match(line)
        if heading_match:
            level = len(heading_match.group(1))
            text = heading_match.group(2).strip()
            while stack and stack[-1][0] >= level:
                stack.pop()
            parent_section = current_section_id()
            section_id = next_section_id
            next_section_id += 1
            stack.append((level, section_id, text))
            path_value = heading_path()
            add(
                "heading",
                text,
                start_line=i + 1,
                end_line=i + 1,
                level=level,
                path_override=path_value,
                section_id=parent_section,
            )
            if not title:
                title = text
            i += 1
            continue

        fence_match = FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)[0]
            width = len(fence_match.group(1))
            start_line = i + 1
            i += 1
            body: list[str] = []
            while i < len(lines):
                close = lines[i].strip()
                if close and set(close) <= {marker} and len(close) >= width:
                    i += 1
                    break
                body.append(lines[i])
                i += 1
            add("code", "\n".join(body), start_line=start_line, end_line=i)
            continue

        if QUOTE_RE.match(line):
            start_line = i + 1
            body: list[str] = []
            while i < len(lines):
                match = QUOTE_RE.match(lines[i])
                if not match:
                    break
                body.append(match.group(1))
                i += 1
            add("quote", _normalise_inline("\n".join(body)), start_line=start_line, end_line=i)
            continue

        if LIST_RE.match(line):
            start_line = i + 1
            body = []
            while i < len(lines):
                current = lines[i]
                if not current.strip():
                    break
                if not LIST_RE.match(current) and not current.startswith((" ", "\t")):
                    break
                body.append(current.rstrip())
                i += 1
            add("list", "\n".join(body), start_line=start_line, end_line=i)
            continue

        if TABLE_RE.match(line) and i + 1 < len(lines) and SEPARATOR_RE.match(lines[i + 1]):
            start_line = i + 1
            body = []
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                body.append(lines[i].rstrip())
                i += 1
            add("table", "\n".join(body), start_line=start_line, end_line=i)
            continue

        start_line = i + 1
        body = []
        while i < len(lines):
            current = lines[i]
            if not current.strip():
                break
            if HEADING_RE.match(current) or FENCE_RE.match(current):
                break
            if QUOTE_RE.match(current) or LIST_RE.match(current):
                break
            if TABLE_RE.match(current) and i + 1 < len(lines) and SEPARATOR_RE.match(lines[i + 1]):
                break
            body.append(current.strip())
            i += 1
        text = _normalise_inline("\n".join(body))
        if text:
            add("paragraph", text, start_line=start_line, end_line=i)

    if not title:
        title = Path(path).stem
    return ParsedDocument(title=title, blocks=tuple(blocks), headings=tuple(headings))


def block_map(parsed: ParsedDocument) -> dict[str, Block]:
    return {block.key: block for block in parsed.blocks}
