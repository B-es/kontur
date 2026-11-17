"""Markdown -> DOCX export with configurable academic templates.

The writer intentionally uses only :mod:`zipfile` and :mod:`xml.etree` instead
of ``python-docx``.  That keeps the local package installable without extra
native/Office dependencies and lets a template be a small JSON file.

A template controls page size/margins, body and heading fonts, line spacing,
first-line indent, justification, title page and table of contents.  It is the
closest practical analogue of a LaTeX class for this prototype.
"""

from __future__ import annotations

import json
import re
import zipfile
from dataclasses import asdict, dataclass, field
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

from .model import Block, ParsedDocument
from .parser import parse_markdown

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"

INLINE_RE = re.compile(
    r"(\*\*.+?\*\*|__.+?__|`[^`\n]+`|\*[^*\n]+\*|\[[^\]\n]+\]\([^)\s]+\))"
)
LINK_RE = re.compile(r"\[([^\]\n]+)\]\(([^)\s]+)\)")


@dataclass(frozen=True, slots=True)
class DocxTemplate:
    name: str
    label: str
    font: str = "Times New Roman"
    font_size: int = 14
    heading_font: str = "Times New Roman"
    heading_sizes: tuple[int, ...] = (18, 16, 14, 13, 12, 12)
    line_spacing: float = 1.5
    margins: tuple[float, float, float, float] = (2.0, 1.5, 2.0, 3.0)
    first_line_cm: float = 1.25
    alignment: str = "both"
    title_page: bool = True
    toc: bool = True
    page_size: tuple[float, float] = (21.0, 29.7)

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        data["heading_sizes"] = list(self.heading_sizes)
        data["margins"] = list(self.margins)
        data["page_size"] = list(self.page_size)
        return data


PRESETS: dict[str, DocxTemplate] = {
    "gost": DocxTemplate(
        name="gost",
        label="ГОСТ-подобный (ВКР)",
        font="Times New Roman",
        font_size=14,
        heading_font="Times New Roman",
        heading_sizes=(18, 16, 14, 13, 12, 12),
        line_spacing=1.5,
        margins=(2.0, 1.5, 2.0, 3.0),
        first_line_cm=1.25,
        alignment="both",
        title_page=True,
        toc=True,
    ),
    "article": DocxTemplate(
        name="article",
        label="Научная статья",
        font="Times New Roman",
        font_size=12,
        heading_font="Times New Roman",
        heading_sizes=(16, 14, 13, 12, 12, 12),
        line_spacing=1.15,
        margins=(2.0, 2.0, 2.0, 2.0),
        first_line_cm=0.0,
        alignment="both",
        title_page=False,
        toc=False,
    ),
    "plain": DocxTemplate(
        name="plain",
        label="Простой документ",
        font="Calibri",
        font_size=11,
        heading_font="Calibri",
        heading_sizes=(16, 14, 12, 12, 11, 11),
        line_spacing=1.15,
        margins=(2.0, 2.0, 2.0, 2.0),
        first_line_cm=0.0,
        alignment="left",
        title_page=False,
        toc=False,
    ),
}


def _cm_twips(value: float) -> int:
    return max(0, int(round(value / 2.54 * 1440)))


def _font_size_half_points(pt: int) -> int:
    return max(2, int(pt * 2))


def _line_twips(multiplier: float) -> int:
    return max(240, int(round(240 * multiplier)))


def _xml(value: str) -> str:
    return escape(value or "")


def load_templates(root: Path) -> dict[str, DocxTemplate]:
    """Return built-in templates merged with custom JSON templates."""
    result = dict(PRESETS)
    custom_dir = Path(root) / ".kontur" / "docx_templates"
    if not custom_dir.is_dir():
        return result
    for path in sorted(custom_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        name = str(data.get("name") or path.stem).strip()
        if not name:
            continue
        result[name] = DocxTemplate(
            name=name,
            label=str(data.get("label") or name),
            font=str(data.get("font") or "Times New Roman"),
            font_size=int(data.get("font_size") or 14),
            heading_font=str(data.get("heading_font") or data.get("font") or "Times New Roman"),
            heading_sizes=tuple(int(x) for x in data.get("heading_sizes") or (18, 16, 14, 13, 12, 12)),
            line_spacing=float(data.get("line_spacing") or 1.5),
            margins=tuple(float(x) for x in data.get("margins") or (2, 1.5, 2, 3)),
            first_line_cm=float(data.get("first_line_cm") or 0),
            alignment=str(data.get("alignment") or "both"),
            title_page=bool(data.get("title_page", True)),
            toc=bool(data.get("toc", True)),
            page_size=tuple(float(x) for x in data.get("page_size") or (21.0, 29.7)),
        )
    return result


def save_template(root: Path, template: DocxTemplate) -> Path:
    directory = Path(root) / ".kontur" / "docx_templates"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{template.name}.json"
    path.write_text(json.dumps(template.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _run(text: str, *, bold: bool = False, italic: bool = False, code: bool = False, template: DocxTemplate) -> str:
    props: list[str] = []
    if bold:
        props.append("<w:b/>")
    if italic:
        props.append("<w:i/>")
    if code:
        props.append(f'<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas"/>')
    rpr = f"<w:rPr>{''.join(props)}</w:rPr>" if props else ""
    return f'<w:r>{rpr}<w:t xml:space="preserve">{_xml(text)}</w:t></w:r>'


def _inline(text: str, template: DocxTemplate, relationships: list[tuple[str, str, str]]) -> str:
    parts: list[str] = []
    cursor = 0
    for match in INLINE_RE.finditer(text):
        if match.start() > cursor:
            parts.append(_run(text[cursor : match.start()], template=template))
        token = match.group(0)
        link = LINK_RE.match(token)
        if link:
            label, target = link.group(1), link.group(2)
            rid = f"rId{len(relationships) + 1}"
            relationships.append((rid, target, "hyperlink"))
            parts.append(
                f'<w:hyperlink r:id="{rid}">{_run(label, template=template)}</w:hyperlink>'
            )
        elif token.startswith("**") or token.startswith("__"):
            parts.append(_run(token[2:-2], bold=True, template=template))
        elif token.startswith("`") and token.endswith("`"):
            parts.append(_run(token[1:-1], code=True, template=template))
        elif token.startswith("*") and token.endswith("*"):
            parts.append(_run(token[1:-1], italic=True, template=template))
        else:
            parts.append(_run(token, template=template))
        cursor = match.end()
    if cursor < len(text):
        parts.append(_run(text[cursor:], template=template))
    return "".join(parts) if parts else _run("", template=template)


def _paragraph(text: str, template: DocxTemplate, relationships: list[tuple[str, str, str]], *, style: str = "Normal", first_line: bool = True, align: str | None = None) -> str:
    indent = f'<w:ind w:firstLine="{_cm_twips(template.first_line_cm)}"/>' if first_line and template.first_line_cm else ""
    alignment = align or template.alignment
    jc = f'<w:jc w:val="{alignment}"/>' if alignment in {"left", "right", "center", "both"} else ""
    return (
        "<w:p><w:pPr>"
        f'<w:pStyle w:val="{style}"/>{jc}{indent}'
        f'<w:spacing w:line="{_line_twips(template.line_spacing)}" w:lineRule="auto" w:after="120"/>'
        "</w:pPr>"
        + _inline(text, template, relationships)
        + "</w:p>"
    )


def _heading(
    block: Block,
    template: DocxTemplate,
    relationships: list[tuple[str, str, str]],
    *,
    page_break: bool = False,
) -> str:
    level = min(max(block.level or 1, 1), 6)
    size = template.heading_sizes[min(level - 1, len(template.heading_sizes) - 1)]
    return (
        "<w:p><w:pPr>"
        f'<w:pStyle w:val="Heading{level}"/>'
        f'<w:spacing w:before="240" w:after="120"/>'
        f'<w:rPr><w:rFonts w:ascii="{_xml(template.heading_font)}" w:hAnsi="{_xml(template.heading_font)}"/>'
        f'<w:b/><w:sz w:val="{_font_size_half_points(size)}"/></w:rPr>'
        "</w:pPr>"
        f'<w:r><w:rPr><w:rFonts w:ascii="{_xml(template.heading_font)}" w:hAnsi="{_xml(template.heading_font)}"/>'
        f'<w:b/><w:sz w:val="{_font_size_half_points(size)}"/></w:rPr>'
        f'<w:t xml:space="preserve">{_xml(block.text)}</w:t></w:r></w:p>'
    )


def _table(block: Block, template: DocxTemplate) -> str:
    rows: list[list[str]] = []
    for line in block.text.splitlines():
        if not line.strip().strip("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if cells and all(set(cell) <= {"-", ":", " "} for cell in cells):
            continue
        rows.append(cells)
    if not rows:
        return ""
    width = max(len(row) for row in rows)
    rows = [row + [""] * (width - len(row)) for row in rows]
    grid = "".join(f'<w:gridCol w:w="{int(9000 / max(1, width))}"/>' for _ in range(width))
    body: list[str] = []
    for row in rows:
        cells = []
        for cell in row:
            cells.append(
                "<w:tc><w:tcPr><w:tcW w:w=\"0\" w:type=\"auto\"/></w:tcPr>"
                "<w:p><w:pPr><w:spacing w:after=\"0\"/></w:pPr>"
                f'<w:r><w:t xml:space="preserve">{_xml(cell)}</w:t></w:r></w:p></w:tc>'
            )
        body.append("<w:tr>" + "".join(cells) + "</w:tr>")
    return (
        "<w:tbl><w:tblPr><w:tblStyle w:val=\"TableGrid\"/><w:tblW w:w=\"0\" w:type=\"auto\"/>"
        "<w:tblBorders>"
        '<w:top w:val="single" w:sz="4"/><w:left w:val="single" w:sz="4"/>'
        '<w:bottom w:val="single" w:sz="4"/><w:right w:val="single" w:sz="4"/>'
        '<w:insideH w:val="single" w:sz="4"/><w:insideV w:val="single" w:sz="4"/>'
        "</w:tblBorders></w:tblPr>"
        f"<w:tblGrid>{grid}</w:tblGrid>"
        + "".join(body)
        + "</w:tbl>"
    )


def _list(block: Block, template: DocxTemplate, relationships: list[tuple[str, str, str]]) -> str:
    paragraphs: list[str] = []
    number = 0
    for line in block.text.splitlines():
        match = re.match(r"^\s*(?:[-*+]|\d+[.)])\s+(.*)$", line)
        if not match:
            continue
        text = match.group(1).strip()
        numbered = bool(re.match(r"^\s*\d", line))
        if numbered:
            number += 1
            prefix = f"{number}. "
        else:
            prefix = "• "
        paragraphs.append(
            _paragraph(prefix + text, template, relationships, first_line=False, align="left")
        )
    return "".join(paragraphs)


def _section_break(template: DocxTemplate) -> str:
    top, right, bottom, left = template.margins
    width, height = template.page_size
    return (
        "<w:p><w:pPr><w:sectPr>"
        '<w:type w:val="nextPage"/>'
        f'<w:pgSz w:w="{_cm_twips(width)}" w:h="{_cm_twips(height)}"/>'
        f'<w:pgMar w:top="{_cm_twips(top)}" w:right="{_cm_twips(right)}" '
        f'w:bottom="{_cm_twips(bottom)}" w:left="{_cm_twips(left)}" '
        'w:header="720" w:footer="720" w:gutter="0"/>'
        "</w:sectPr></w:pPr></w:p>"
    )


def _title_page(parsed: ParsedDocument, template: DocxTemplate, author: str) -> str:
    parts = [
        _paragraph("", template, [], first_line=False),
        _paragraph("", template, [], first_line=False),
        _paragraph(parsed.title or "Работа", template, [], first_line=False, align="center"),
        _paragraph("", template, [], first_line=False),
        _paragraph(author or "", template, [], first_line=False, align="center"),
        _paragraph("", template, [], first_line=False),
        _paragraph("2026", template, [], first_line=False, align="center"),
    ]
    return "".join(parts)


def _toc(*, page_break: bool = False) -> str:
    return (
        "<w:p><w:pPr><w:pStyle w:val=\"Heading1\"/></w:pPr>"
        "<w:r><w:t>Оглавление</w:t></w:r></w:p>"
        "<w:p><w:r><w:fldChar w:fldCharType=\"begin\"/></w:r>"
        "<w:r><w:instrText xml:space=\"preserve\"> TOC \\o \"1-3\" \\h \\z \\u </w:instrText></w:r>"
        "<w:r><w:fldChar w:fldCharType=\"separate\"/></w:r>"
        "<w:r><w:t>Оглавление обновится в Word (F9).</w:t></w:r>"
        "<w:r><w:fldChar w:fldCharType=\"end\"/></w:r></w:p>"
    )


def export_docx(
    parsed: ParsedDocument,
    *,
    template: DocxTemplate,
    author: str = "",
) -> bytes:
    relationships: list[tuple[str, str, str]] = []
    body: list[str] = []
    if template.title_page:
        body.append(_title_page(parsed, template, author))
        body.append(_section_break(template))
    if template.toc:
        body.append(_toc())
        body.append(_section_break(template))
    for block in parsed.blocks:
        if block.kind == "heading":
            body.append(_heading(block, template, relationships))
        elif block.kind == "list":
            body.append(_list(block, template, relationships))
        elif block.kind == "table":
            body.append(_table(block, template))
        elif block.kind == "code":
            body.append(
                _paragraph(block.text, template, relationships, first_line=False, align="left")
            )
        elif block.kind == "quote":
            body.append(
                _paragraph(block.text, template, relationships, first_line=False, align="left")
            )
        else:
            body.append(_paragraph(block.text, template, relationships))

    top, right, bottom, left = template.margins
    width, height = template.page_size
    sect = (
        "<w:sectPr>"
        f'<w:pgSz w:w="{_cm_twips(width)}" w:h="{_cm_twips(height)}"/>'
        f'<w:pgMar w:top="{_cm_twips(top)}" w:right="{_cm_twips(right)}" '
        f'w:bottom="{_cm_twips(bottom)}" w:left="{_cm_twips(left)}" '
        'w:header="720" w:footer="720" w:gutter="0"/>'
        "</w:sectPr>"
    )
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{W_NS}" xmlns:r="{R_NS}">'
        "<w:body>" + "".join(body) + sect + "</w:body></w:document>"
    )

    styles_xml = _styles_xml(template)
    rels_xml = _document_rels(relationships)
    return _zip_docx(
        document_xml=document_xml,
        styles_xml=styles_xml,
        rels_xml=rels_xml,
        title=parsed.title,
        author=author,
    )


def _styles_xml(template: DocxTemplate) -> str:
    size = _font_size_half_points(template.font_size)
    line = _line_twips(template.line_spacing)
    headings: list[str] = []
    for level, heading_size in enumerate(template.heading_sizes, start=1):
        headings.append(
            f'<w:style w:type="paragraph" w:styleId="Heading{level}">'
            f'<w:name w:val="heading {level}"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/>'
            f'<w:qFormat/><w:pPr><w:keepNext/><w:outlineLvl w:val="{level - 1}"/>'
            f'<w:spacing w:before="240" w:after="120"/></w:pPr>'
            f'<w:rPr><w:rFonts w:ascii="{_xml(template.heading_font)}" w:hAnsi="{_xml(template.heading_font)}"/>'
            f'<w:b/><w:sz w:val="{_font_size_half_points(heading_size)}"/></w:rPr></w:style>'
        )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:styles xmlns:w="{W_NS}">'
        "<w:docDefaults><w:rPrDefault><w:rPr>"
        f'<w:rFonts w:ascii="{_xml(template.font)}" w:hAnsi="{_xml(template.font)}" w:cs="{_xml(template.font)}"/>'
        f'<w:sz w:val="{size}"/><w:szCs w:val="{size}"/><w:lang w:val="ru-RU"/>'
        "</w:rPr></w:rPrDefault>"
        f'<w:pPrDefault><w:pPr><w:spacing w:line="{line}" w:lineRule="auto" w:after="120"/></w:pPr></w:pPrDefault>'
        "</w:docDefaults>"
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal">'
        '<w:name w:val="Normal"/><w:qFormat/></w:style>'
        '<w:style w:type="table" w:styleId="TableGrid"><w:name w:val="Table Grid"/>'
        '<w:tblPr><w:tblBorders>'
        '<w:top w:val="single" w:sz="4"/><w:left w:val="single" w:sz="4"/>'
        '<w:bottom w:val="single" w:sz="4"/><w:right w:val="single" w:sz="4"/>'
        '<w:insideH w:val="single" w:sz="4"/><w:insideV w:val="single" w:sz="4"/>'
        "</w:tblBorders></w:tblPr></w:style>"
        + "".join(headings)
        + "</w:styles>"
    )


def _document_rels(relationships: list[tuple[str, str, str]]) -> str:
    items = [
        f'<Relationship Id="{rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="{_xml(target)}" TargetMode="External"/>'
        for rid, target, kind in relationships
        if kind == "hyperlink"
    ]
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{REL_NS}">' + "".join(items) + "</Relationships>"
    )


def _zip_docx(*, document_xml: str, styles_xml: str, rels_xml: str, title: str, author: str) -> bytes:
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Types xmlns="{CT_NS}">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        '<Override PartName="/docProps/core.xml" '
        'ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{REL_NS}">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
        "</Relationships>"
    )
    core = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
        'xmlns:dcmitype="http://purl.org/dc/dcmitype/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        f"<dc:title>{_xml(title)}</dc:title><dc:creator>{_xml(author)}</dc:creator>"
        "<cp:lastModifiedBy>kontur</cp:lastModifiedBy></cp:coreProperties>"
    )
    settings = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:settings xmlns:w="{W_NS}"><w:zoom w:percent="100"/>'
        '<w:defaultTabStop w:val="708"/></w:settings>'
    )
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("docProps/core.xml", core)
        zf.writestr("word/document.xml", document_xml)
        zf.writestr("word/styles.xml", styles_xml)
        zf.writestr("word/settings.xml", settings)
        zf.writestr("word/_rels/document.xml.rels", rels_xml)
    return buffer.getvalue()


def export_markdown_as_docx(
    content: str,
    path: str,
    *,
    template: DocxTemplate,
    author: str = "",
) -> bytes:
    parsed = parse_markdown(content, path)
    return export_docx(parsed, template=template, author=author)
