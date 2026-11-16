"""Read-only DOCX adapter.

The adapter converts a ``.docx`` file to Markdown-like text so the rest of the
content layer (blocks, diff, graph, sources, comments) can work with Word
documents without a second document model.  It deliberately uses only the
standard library: Word files are ZIP containers with XML inside.
"""

from __future__ import annotations

import re
import zipfile
from io import BytesIO
from pathlib import Path
from typing import Iterable

from .model import ParsedDocument
from .parser import parse_markdown

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"

_HEADING_RE = re.compile(r"(?:heading|заголовок)\s*([1-6])", re.IGNORECASE)
_STYLE_HEADING_RE = re.compile(r"^(?:heading|заголовок)\s*([1-6])$", re.IGNORECASE)


def _text(element) -> str:
    parts: list[str] = []
    for node in element.iter():
        if node.tag == W + "t":
            parts.append(node.text or "")
        elif node.tag == W + "tab":
            parts.append("\t")
        elif node.tag in (W + "br", W + "cr"):
            parts.append("\n")
        elif node.tag == W + "noBreakHyphen":
            parts.append("-")
    return "".join(parts)


def _run_text(run) -> str:
    parts: list[str] = []
    for child in run:
        if child.tag == W + "t":
            parts.append(child.text or "")
        elif child.tag == W + "tab":
            parts.append("\t")
        elif child.tag in (W + "br", W + "cr"):
            parts.append("\n")
        elif child.tag == W + "noBreakHyphen":
            parts.append("-")
        elif child.tag == W + "sym":
            char = child.get(W + "char")
            if char:
                try:
                    parts.append(chr(int(char, 16)))
                except ValueError:
                    pass
    return "".join(parts)


def _rels(zf: zipfile.ZipFile) -> dict[str, str]:
    try:
        data = zf.read("word/_rels/document.xml.rels")
    except KeyError:
        return {}
    import xml.etree.ElementTree as ET

    root = ET.fromstring(data)
    result: dict[str, str] = {}
    for rel in root:
        rid = rel.get("Id")
        target = rel.get("Target", "")
        if rid and target:
            result[rid] = target
    return result


def _styles(zf: zipfile.ZipFile) -> dict[str, str]:
    try:
        data = zf.read("word/styles.xml")
    except KeyError:
        return {}
    import xml.etree.ElementTree as ET

    root = ET.fromstring(data)
    styles: dict[str, str] = {}
    for style in root.findall(W + "style"):
        style_id = style.get(W + "styleId")
        name_el = style.find(W + "name")
        name = name_el.get(W + "val") if name_el is not None else ""
        if style_id:
            styles[style_id] = (name or style_id).strip()
    return styles


def _numbering(zf: zipfile.ZipFile) -> dict[str, dict[int, str]]:
    """Map numId -> ilvl -> numFmt."""
    try:
        data = zf.read("word/numbering.xml")
    except KeyError:
        return {}
    import xml.etree.ElementTree as ET

    root = ET.fromstring(data)
    abstract: dict[str, dict[int, str]] = {}
    for absnum in root.findall(W + "abstractNum"):
        abs_id = absnum.get(W + "abstractNumId")
        if not abs_id:
            continue
        levels: dict[int, str] = {}
        for lvl in absnum.findall(W + "lvl"):
            level = lvl.get(W + "ilvl")
            fmt = lvl.find(W + "numFmt")
            if level is not None:
                levels[int(level)] = fmt.get(W + "val") if fmt is not None else "decimal"
        abstract[abs_id] = levels
    result: dict[str, dict[int, str]] = {}
    for num in root.findall(W + "num"):
        num_id = num.get(W + "numId")
        ref = num.find(W + "abstractNumId")
        if num_id and ref is not None:
            result[num_id] = abstract.get(ref.get(W + "val"), {})
    return result


def _paragraph_markdown(
    paragraph,
    styles: dict[str, str],
    numbering: dict[str, dict[int, str]],
    rels: dict[str, str],
    counters: dict[tuple[str, int], int],
) -> str:
    ppr = paragraph.find(W + "pPr")
    style_id = ""
    if ppr is not None:
        style_el = ppr.find(W + "pStyle")
        if style_el is not None:
            style_id = style_el.get(W + "val") or ""
    style_name = styles.get(style_id, style_id).strip()
    style_key = style_name.casefold()

    # Runs and hyperlinks (in document order).
    pieces: list[str] = []
    for child in paragraph:
        if child.tag == W + "hyperlink":
            rid = child.get(R + "id")
            text = _text(child).strip()
            if not text:
                continue
            target = rels.get(rid or "")
            if target and target.startswith(("http://", "https://")):
                pieces.append(f"[{text}]({target})")
            else:
                pieces.append(text)
        elif child.tag == W + "r":
            pieces.append(_run_text(child))
    text = "".join(pieces).strip()
    if not text:
        return ""

    match = _STYLE_HEADING_RE.match(style_key) or _HEADING_RE.search(style_key)
    if match:
        level = int(match.group(1))
        return "#" * level + " " + text

    if style_key in {"title", "заголовок документа"}:
        return "# " + text

    if "quote" in style_key or "цитат" in style_key:
        return "> " + text

    prefix = ""
    level = 0
    num_id = ""
    if ppr is not None:
        num_pr = ppr.find(W + "numPr")
        if num_pr is not None:
            ilvl_el = num_pr.find(W + "ilvl")
            num_el = num_pr.find(W + "numId")
            level = int(ilvl_el.get(W + "val") or 0) if ilvl_el is not None else 0
            num_id = num_el.get(W + "val") or "" if num_el is not None else ""

    if num_id:
        fmt = numbering.get(num_id, {}).get(level, "decimal")
        indent = "  " * level
        if fmt in {"bullet", "none"}:
            prefix = indent + "- "
        else:
            key = (num_id, level)
            counters[key] = counters.get(key, 0) + 1
            prefix = indent + f"{counters[key]}. "
    elif "list bullet" in style_key or "список" in style_key and "марк" in style_key:
        prefix = "- "
    elif "list number" in style_key or "нумерован" in style_key:
        prefix = "1. "

    if prefix:
        return prefix + text
    return text


def _cell_text(cell) -> str:
    paragraphs = [ _text(p).strip() for p in cell.findall(W + "p") ]
    return " ".join(p for p in paragraphs if p).replace("|", "\\|")


def _table_markdown(table) -> str:
    rows: list[list[str]] = []
    for tr in table.findall(W + "tr"):
        cells = [ _cell_text(tc) for tc in tr.findall(W + "tc") ]
        if cells:
            rows.append(cells)
    if not rows:
        return ""
    width = max(len(row) for row in rows)
    rows = [row + [""] * (width - len(row)) for row in rows]
    lines = ["| " + " | ".join(rows[0]) + " |"]
    lines.append("| " + " | ".join("---" for _ in range(width)) + " |")
    for row in rows[1:]:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def docx_to_markdown(data: bytes) -> str:
    import xml.etree.ElementTree as ET

    with zipfile.ZipFile(BytesIO(data)) as zf:
        try:
            document = ET.fromstring(zf.read("word/document.xml"))
        except KeyError as exc:
            raise ValueError("not a DOCX file: missing word/document.xml") from exc
        styles = _styles(zf)
        numbering = _numbering(zf)
        rels = _rels(zf)

    body = document.find(W + "body")
    if body is None:
        return ""

    blocks: list[str] = []
    counters: dict[tuple[str, int], int] = {}
    for child in body:
        if child.tag == W + "p":
            line = _paragraph_markdown(child, styles, numbering, rels, counters)
            if line:
                blocks.append(line)
        elif child.tag == W + "tbl":
            table = _table_markdown(child)
            if table:
                blocks.append(table)
    return "\n\n".join(blocks).strip() + ("\n" if blocks else "")


class DocxDocumentType:
    name = "docx"
    extensions = (".docx",)
    editor = "readonly"
    binary = True

    def read(self, path: str | Path) -> str:
        return docx_to_markdown(Path(path).read_bytes())

    def parse(self, path: str | Path, content: str) -> ParsedDocument:
        return parse_markdown(content, path)

    def render(self, content: str) -> str:
        from .registry import MarkdownDocumentType

        return MarkdownDocumentType().render(content)
