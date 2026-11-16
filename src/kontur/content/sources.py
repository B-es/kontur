"""Sources, bibliography entries and numeric citations.

The content layer treats a citation as a link from a text block to a numbered
source.  A source may be imported from a bibliography section or added by hand;
until it exists, the citation is a *future* (empty) reference and the graph
marks it as missing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from .model import (
    Block,
    CitationDraft,
    ParsedDocument,
    RecommendationDraft,
    Source,
    SourceDraft,
)

SOURCE_HEADINGS = {
    "список источников",
    "список литературы",
    "источники",
    "литература",
    "библиография",
    "references",
    "bibliography",
    "sources",
}

URL_RE = re.compile(r"https?://[^\s<>()\[\]{}]+")
DOI_RE = re.compile(r"\b10\.\d{4,9}/[^\s\]\),]+", re.IGNORECASE)
YEAR_RE = re.compile(r"\b(19|20)\d{2}\b")
ENTRY_RE = re.compile(
    r"^\s*(?:[-*+]\s*)?(?:\[(\d{1,3})\]|(\d{1,3})[.)])\s*(.+?)\s*$"
)
CITATION_RE = re.compile(r"\[(\d{1,3}(?:\s*[,;–—-]\s*\d{1,3})*)\]")
LINK_RE = re.compile(r"\[[^\]\n]{1,160}\]\([^)\s]{1,400}\)")
TABLE_ENTRY_RE = re.compile(
    r"^\s*\|\s*(\d{1,3})\s*\|\s*(.+?)\s*\|\s*$"
)
STOPWORDS = {
    "это",
    "этот",
    "эта",
    "эти",
    "для",
    "или",
    "при",
    "как",
    "что",
    "чем",
    "так",
    "все",
    "его",
    "она",
    "они",
    "было",
    "были",
    "есть",
    "может",
    "также",
    "который",
    "которая",
    "которые",
    "только",
    "через",
    "после",
    "перед",
    "между",
    "более",
    "менее",
    "the",
    "and",
    "for",
    "with",
    "from",
    "that",
    "this",
    "are",
    "was",
    "were",
}


def normalize_heading(text: str) -> str:
    return text.strip().strip(" .:—-").lower()


def is_bibliography_block(block: Block) -> bool:
    """Whether the block belongs to a bibliography/source-list section."""

    return any(normalize_heading(part) in SOURCE_HEADINGS for part in block.heading_path)


def _clean_title(value: str) -> str:
    value = LINK_RE.sub(lambda match: match.group(0).split("](", 1)[0].lstrip("["), value)
    value = URL_RE.sub("", value)
    value = value.strip(" .;:—-–—")
    value = re.sub(r"\s+", " ", value)
    return value[:300]


def _entry_from_line(number: int, raw: str, *, work_key: str, doc_path: str) -> SourceDraft:
    raw = raw.strip()
    url_match = URL_RE.search(raw)
    url = url_match.group(0).rstrip(".,;:!?)]}»\"'") if url_match else ""
    doi_match = DOI_RE.search(raw)
    doi = doi_match.group(0).rstrip(".,;") if doi_match else ""
    year_match = YEAR_RE.search(raw)
    year = year_match.group(0) if year_match else ""
    title = _clean_title(raw)
    if not title:
        title = url or f"Источник {number}"
    return SourceDraft(
        work_key=work_key,
        number=number,
        title=title,
        year=year,
        url=url,
        doi=doi,
        kind="web" if url else "book",
        doc_path=doc_path,
        raw=raw,
        origin="bibliography",
    )


def parse_source_list(
    text: str,
    *,
    work_key: str,
    doc_path: str = "",
) -> list[SourceDraft]:
    """Parse a pasted list of sources.

    Accepted forms::

        [1] Иванов И. И. Название. 2024. https://...
        2. Петров П. П. Название. 2023.

    Lines without a number are numbered sequentially.  The result is ordered by
    source number and de-duplicated (the last entry with a number wins).
    """

    drafts: dict[int, SourceDraft] = {}
    next_number = 1
    for line in text.splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#"):
            continue
        match = ENTRY_RE.match(raw)
        if match:
            number = int(match.group(1) or match.group(2))
            body = match.group(3).strip()
        else:
            number = next_number
            body = raw
        if not body:
            continue
        draft = _entry_from_line(number, body, work_key=work_key, doc_path=doc_path)
        drafts[number] = replace(draft, origin="manual")
        next_number = max(next_number, number + 1)
    return [drafts[number] for number in sorted(drafts)]


def _bibliography_starts(parsed: ParsedDocument) -> list[tuple[int, int]]:
    """Return (ordinal, level) for real and pseudo bibliography headings.

    DOCX files often lose Word heading styles: a line like «Источники:»
    becomes a plain paragraph.  Treat such a paragraph as a section start when
    it is immediately followed by numbered entries.
    """

    starts: set[tuple[int, int]] = set()
    for heading in parsed.headings:
        if normalize_heading(heading.text) in SOURCE_HEADINGS:
            starts.add((heading.ordinal, heading.level or 1))
    blocks = list(parsed.blocks)
    for index, block in enumerate(blocks):
        if block.kind == "heading":
            continue
        if block.kind not in {"paragraph", "list"}:
            continue
        if normalize_heading(block.text) not in SOURCE_HEADINGS:
            continue
        following = blocks[index + 1 : index + 5]
        has_entry = any(
            ENTRY_RE.match(line)
            for candidate in following
            for line in (candidate.raw or candidate.text).splitlines()
        )
        if has_entry:
            starts.add((block.ordinal, 6))
    return sorted(starts)


def parse_bibliography(
    parsed: ParsedDocument,
    *,
    work_key: str,
    doc_path: str,
) -> list[SourceDraft]:
    """Extract numbered entries from «Список литературы»/«Источники» sections."""

    drafts: list[SourceDraft] = []
    for start_ordinal, level in _bibliography_starts(parsed):
        end_ordinal = len(parsed.blocks)
        for later in parsed.headings:
            if later.ordinal > start_ordinal and (later.level or 1) <= level:
                end_ordinal = later.ordinal
                break
        for block in parsed.blocks:
            if block.ordinal <= start_ordinal or block.ordinal >= end_ordinal:
                continue
            if block.kind == "code":
                continue
            for line in (block.raw or block.text).splitlines():
                table_match = TABLE_ENTRY_RE.match(line)
                if table_match:
                    number = int(table_match.group(1))
                    drafts.append(
                        _entry_from_line(
                            number,
                            table_match.group(2),
                            work_key=work_key,
                            doc_path=doc_path,
                        )
                    )
                    continue
                match = ENTRY_RE.match(line)
                if not match:
                    continue
                number = int(match.group(1) or match.group(2))
                drafts.append(
                    _entry_from_line(
                        number,
                        match.group(3),
                        work_key=work_key,
                        doc_path=doc_path,
                    )
                )
    unique: dict[int, SourceDraft] = {}
    for draft in drafts:
        unique.setdefault(draft.number, draft)
    return list(unique.values())


def expand_numbers(token: str) -> list[int]:
    numbers: list[int] = []
    for part in re.split(r"[,;]", token):
        part = part.strip()
        range_match = re.match(r"^(\d{1,3})\s*[–—-]\s*(\d{1,3})$", part)
        if range_match:
            start = int(range_match.group(1))
            end = int(range_match.group(2))
            if 0 < start <= end and end - start <= 50:
                numbers.extend(range(start, end + 1))
            continue
        if part.isdigit():
            numbers.append(int(part))
    return sorted(dict.fromkeys(numbers))


def parse_citations(parsed: ParsedDocument, doc_path: str) -> list[CitationDraft]:
    """Find numeric citations such as [1], [1, 2] and [1–3] in text blocks."""

    drafts: list[CitationDraft] = []
    for block in parsed.blocks:
        if block.kind == "code" or is_bibliography_block(block):
            continue
        text = LINK_RE.sub(" ", block.text or block.raw)
        for match in CITATION_RE.finditer(text):
            for number in expand_numbers(match.group(1)):
                drafts.append(
                    CitationDraft(
                        doc_path=doc_path,
                        block_key=block.key,
                        number=number,
                        context=(block.text or "").strip()[:600],
                        anchor=f"[{number}]",
                    )
                )
    unique: dict[tuple[str, int], CitationDraft] = {}
    for draft in drafts:
        unique.setdefault((draft.block_key, draft.number), draft)
    return list(unique.values())


def _tokens(text: str) -> set[str]:
    return {
        token
        for token in re.findall(r"[A-Za-zА-Яа-яЁё0-9]{4,}", text.casefold())
        if token not in STOPWORDS
    }


def source_matches_context(source: Source, context: str) -> bool:
    source_tokens = _tokens(" ".join((source.title, source.authors, source.note)))
    if not source_tokens:
        return False
    return bool(source_tokens & _tokens(context))


def recommendations_for_citation(
    citation,
    source: Source | None,
) -> list[RecommendationDraft]:
    """Return deterministic recommendations for one citation."""

    fingerprint_prefix = f"{citation.doc_path}|{citation.block_key}|{citation.number}"
    if source is None:
        return [
            RecommendationDraft(
                doc_path=citation.doc_path,
                block_key=citation.block_key,
                kind="missing_source",
                message=(
                    f"Источник {citation.anchor} не найден. Добавьте его в список "
                    "литературы или в реестр источников — тогда ссылка станет реальной."
                ),
                severity="high",
                anchor=citation.anchor,
                citation_id=citation.id,
                fingerprint=f"{fingerprint_prefix}|missing_source",
            )
        ]
    if not source_matches_context(source, citation.context):
        return [
            RecommendationDraft(
                doc_path=citation.doc_path,
                block_key=citation.block_key,
                kind="check_source",
                message=(
                    f"Источник {citation.anchor} «{source.title}» добавлен, но в его "
                    "названии нет слов из утверждения. Проверьте, что он действительно "
                    "подтверждает сказанное."
                ),
                severity="medium",
                anchor=citation.anchor,
                citation_id=citation.id,
                fingerprint=f"{fingerprint_prefix}|check_source",
            )
        ]
    return [
        RecommendationDraft(
            doc_path=citation.doc_path,
            block_key=citation.block_key,
            kind="source_added",
            message=(
                f"Источник {citation.anchor} «{source.title}» найден. Проверьте, что "
                "цитата и утверждение соответствуют источнику."
            ),
            severity="low",
            anchor=citation.anchor,
            citation_id=citation.id,
            fingerprint=f"{fingerprint_prefix}|source_added",
        )
    ]
