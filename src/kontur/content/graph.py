"""Entity/relationship graph for one Markdown document.

The graph is derived, not stored: it is rebuilt from the current document
content whenever the web page or API asks for it.  This keeps the graph in
sync with edits and avoids a second source of truth next to the Markdown file.

The extractor is deliberately syntactic.  It recognises explicit signals that
authors already use in academic Markdown:

* headings become sections;
* ``**bold**`` and ``__bold__`` become terms;
* inline code becomes terms;
* Markdown links become references, and the link label becomes a term;
* terms mentioned in the same block are connected by co-occurrence edges.

A later NLP/LLM extractor can be added behind the same ``DocumentGraph``
interface without changing the web layer.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from .model import Block, Citation, ParsedDocument, Source

LINK_RE = re.compile(
    r"\[([^\]\n]{1,160})\]\(([^)\s]{1,400})(?:\s+[\"'][^\"']*[\"'])?\)"
)
URL_RE = re.compile(r"https?://[^\s<>()\[\]{}]+")
BOLD_RE = re.compile(r"\*\*(.{1,160}?)\*\*|__(.{1,160}?)__")
CODE_RE = re.compile(r"`([^`\n]{1,160})`")
QUOTE_RE = re.compile(r"«([^»\n]{2,80})»|\"([^\"\n]{2,80})\"")
ABBR_RE = re.compile(
    r"(?<![A-Za-zА-Яа-яЁё])(?:[A-ZА-ЯЁ]{2,}|[A-Za-z]+[A-Z][A-Za-z]*)(?![A-Za-zА-Яа-яЁё])"
)

MAX_NODES = 260
MAX_EDGES = 520

SENTENCE_RE = re.compile(r"(?<=[.!?…])\s+|\n+")
WORD_RE = re.compile(r"[A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё-]{2,}")

# Conservative stop list: it is used only to split a sentence into candidate
# noun phrases.  We do not try to lemmatise or parse morphology; a keyphrase is
# a short sequence of content words that recurs in the text.
STOP_WORDS = frozenset(
    """
    и в во на с со по для из от до за к ко о об обо при про через без
    а но или либо что чтобы как так это эти этот эта тот та те
    не ни же ли бы уже еще ещё только также тоже
    является являются был была было были будет будут можно нужно
    все всё весь вся все которые который которая которое которых
    его её ее их наш наша наше наши ваш ваша ваше ваши
    the a an of in on at to for from by with without and or but
    is are was were be been being this that these those it its
    """.split()
)

GENERIC_TERMS = frozenset(
    """
    работа работы работе работу работой работе тексте текст документа документ
    раздел разделе глава главе пример примеры рисунок таблица часть части
    вывод выводы результат результаты данные значение значения
    """.split()
)

NODE_KIND_LABELS: dict[str, str] = {
    "document": "документ",
    "section": "раздел",
    "entity": "сущность",
    "reference": "ссылка",
}

RELATION_LABELS: dict[str, str] = {
    "contains": "содержит",
    "mentions": "упоминает",
    "links_to": "ссылается на",
    "co_occurs": "в одном предложении",
    "cites": "цитирует",
    "defines": "определяет",
}

DEFINITION_RE = re.compile(
    r"(?:\*\*|__)(?P<term>[^*_\n]{2,80})(?:\*\*|__)\s*(?:—|–|-|:)\s*(?P<definition>[^\n]{3,240})"
)


def _clean_label(value: str) -> str:
    value = re.sub(r"\s+", " ", value or "").strip()
    value = value.lstrip("([{«\"'")
    value = value.rstrip(".,;:!?)]}»\"'")
    return value.strip()


def _stable_id(prefix: str, value: str) -> str:
    digest = hashlib.sha1(value.casefold().encode("utf-8")).hexdigest()[:12]
    return f"{prefix}:{digest}"


@dataclass(frozen=True, slots=True)
class GraphNode:
    id: str
    kind: str
    label: str
    detail: str = ""
    level: int = 0
    status: str = ""

    @property
    def kind_label(self) -> str:
        return NODE_KIND_LABELS.get(self.kind, self.kind)

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "kind": self.kind,
            "kind_label": self.kind_label,
            "label": self.label,
            "detail": self.detail,
            "level": self.level,
            "status": self.status,
        }


@dataclass(frozen=True, slots=True)
class GraphEdge:
    source: str
    target: str
    relation: str
    detail: str = ""

    @property
    def relation_label(self) -> str:
        return RELATION_LABELS.get(self.relation, self.relation)

    def to_dict(self) -> dict[str, object]:
        return {
            "source": self.source,
            "target": self.target,
            "relation": self.relation,
            "relation_label": self.relation_label,
            "detail": self.detail,
        }


@dataclass(frozen=True, slots=True)
class DocumentGraph:
    path: str
    title: str
    nodes: tuple[GraphNode, ...]
    edges: tuple[GraphEdge, ...]

    @property
    def node_map(self) -> dict[str, GraphNode]:
        return {node.id: node for node in self.nodes}

    @property
    def sections(self) -> tuple[GraphNode, ...]:
        return tuple(node for node in self.nodes if node.kind == "section")

    @property
    def entities(self) -> tuple[GraphNode, ...]:
        return tuple(node for node in self.nodes if node.kind == "entity")

    @property
    def references(self) -> tuple[GraphNode, ...]:
        return tuple(node for node in self.nodes if node.kind == "reference")

    @property
    def stats(self) -> dict[str, int]:
        return {
            "nodes": len(self.nodes),
            "edges": len(self.edges),
            "sections": len(self.sections),
            "entities": len(self.entities),
            "references": len(self.references),
        }

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "title": self.title,
            "stats": self.stats,
            "nodes": [node.to_dict() for node in self.nodes],
            "edges": [edge.to_dict() for edge in self.edges],
        }


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in SENTENCE_RE.split(text) if part.strip()]


def _is_term(label: str) -> bool:
    """Reject sentence fragments and overly generic one-word labels."""
    if not label or len(label) < 3 or len(label) > 80:
        return False
    words = label.split()
    if not words or len(words) > 5:
        return False
    if words[0].casefold() in STOP_WORDS or words[-1].casefold() in STOP_WORDS:
        return False
    if label.casefold() in GENERIC_TERMS:
        return False
    return bool(WORD_RE.search(label))


def _extract_keyphrases(blocks: Sequence[Block], limit: int = 40) -> list[str]:
    """Extract recurring multi-word noun-like phrases from prose.

    This is intentionally a small RAKE-like pass, not an NLP pipeline: content
    words are grouped inside a sentence, candidates are scored by frequency and
    length, and a candidate that is only a fragment of a longer selected
    candidate is dropped.
    """

    counts: Counter[str] = Counter()
    display: dict[str, str] = {}
    for block in blocks:
        if block.kind in {"code", "heading", "table"}:
            continue
        for sentence in _sentences(block.text):
            tokens = [match.group(0) for match in WORD_RE.finditer(sentence)]
            if not tokens:
                continue
            for size in range(2, 5):
                for start in range(0, len(tokens) - size + 1):
                    phrase = tokens[start : start + size]
                    if any(token.casefold() in STOP_WORDS for token in phrase):
                        continue
                    label = " ".join(phrase)
                    if not _is_term(label):
                        continue
                    key = label.casefold()
                    counts[key] += 1
                    display.setdefault(key, label)
    ranked = sorted(
        ((key, count) for key, count in counts.items() if count >= 2),
        key=lambda item: (-item[1], -len(item[0]), item[0]),
    )
    selected: list[str] = []
    for key, _count in ranked:
        if len(selected) >= limit:
            break
        if any(key in other.casefold() or other.casefold() in key for other in selected):
            continue
        selected.append(display[key])
    return selected


def _contains_label(text: str, label: str) -> bool:
    if not label:
        return False
    pattern = r"(?<![\wА-Яа-яЁё])" + re.escape(label) + r"(?![\wА-Яа-яЁё])"
    return re.search(pattern, text, flags=re.IGNORECASE) is not None


def _extract_items(text: str) -> list[tuple[str, str, str | None]]:
    """Return ``(label, detail, link_target)`` for explicit Markdown signals."""

    items: list[tuple[str, str, str | None]] = []
    seen: set[tuple[str, str, str | None]] = set()

    def add(label: str, detail: str, target: str | None = None) -> None:
        label = _clean_label(label)
        minimum = 2
        if len(label) < minimum or len(label) > 120:
            return
        if detail in {"термин", "код", "сокращение"} and not _is_term(label):
            return
        key = (label.casefold(), detail, target)
        if key in seen:
            return
        seen.add(key)
        items.append((label, detail, target))

    for match in LINK_RE.finditer(text):
        target = match.group(2).strip().strip("<>")
        label = _clean_label(match.group(1)) or target
        add(label, "ссылка", target)

    # The link label is already represented above; do not count it again as a
    # bold/code term inside the same link.
    without_links = LINK_RE.sub(" ", text)
    for match in URL_RE.finditer(without_links):
        url = match.group(0).rstrip(".,;:!?)]}»\"'")
        if url:
            add(url, "ссылка", url)
    for match in QUOTE_RE.finditer(without_links):
        add(match.group(1) or match.group(2) or "", "термин")
    for match in BOLD_RE.finditer(without_links):
        label = match.group(1) or match.group(2) or ""
        add(label, "термин")
    for match in CODE_RE.finditer(without_links):
        add(match.group(1), "код")
    for match in ABBR_RE.finditer(without_links):
        add(match.group(0), "сокращение")

    return items


def build_document_graph(
    parsed: ParsedDocument,
    path: str,
    *,
    title: str | None = None,
    citations: Sequence[Citation] = (),
    sources: Mapping[int, Source] | None = None,
) -> DocumentGraph:
    """Build a per-document entity/relationship graph from parsed Markdown."""

    sources = sources or {}
    keyphrases = _extract_keyphrases(parsed.blocks)
    nodes: dict[str, GraphNode] = {}
    edges: list[GraphEdge] = []
    edge_keys: set[tuple[str, str, str]] = set()
    block_section: dict[str, str] = {}

    def add_node(node: GraphNode) -> GraphNode | None:
        if node.id not in nodes and len(nodes) >= MAX_NODES:
            return None
        nodes.setdefault(node.id, node)
        return nodes[node.id]

    def add_edge(source: str, target: str, relation: str, detail: str = "") -> None:
        if source == target or len(edges) >= MAX_EDGES:
            return
        key = (source, target, relation)
        if key in edge_keys:
            return
        edge_keys.add(key)
        edges.append(GraphEdge(source=source, target=target, relation=relation, detail=detail))

    document_id = "document"
    add_node(
        GraphNode(
            id=document_id,
            kind="document",
            label=title or parsed.title,
            detail=path,
        )
    )

    section_stack: list[Block] = []
    current_section_id: str | None = None

    def add_mentions(source_id: str, block: Block) -> None:
        if block.kind == "code":
            return
        mentioned: list[str] = []
        labels: dict[str, str] = {}

        def mention(label: str, detail: str) -> None:
            label = _clean_label(label)
            if not _is_term(label):
                return
            entity = add_node(
                GraphNode(
                    id=_stable_id("entity", label),
                    kind="entity",
                    label=label,
                    detail=detail,
                )
            )
            if entity is None:
                return
            add_edge(source_id, entity.id, "mentions", detail)
            mentioned.append(entity.id)
            labels[entity.id] = entity.label

        for label, detail, target in _extract_items(block.text):
            mention(label, detail)
            if target:
                reference = add_node(
                    GraphNode(
                        id=_stable_id("reference", target),
                        kind="reference",
                        label=target,
                        detail="внешняя/внутренняя ссылка",
                    )
                )
                if reference is not None:
                    add_edge(
                        _stable_id("entity", _clean_label(label)),
                        reference.id,
                        "links_to",
                        target,
                    )

        # Recurring phrases are real document terms, not fragments of a random
        # phrase.  They are added only if the block actually contains them.
        for phrase in keyphrases:
            if _contains_label(block.text, phrase):
                mention(phrase, "термин")

        for match in DEFINITION_RE.finditer(block.text):
            term = _clean_label(match.group("term"))
            definition = _clean_label(match.group("definition"))
            if not _is_term(term):
                continue
            mention(term, "определение")
            entity_id = _stable_id("entity", term)
            add_edge(source_id, entity_id, "defines", definition[:240])

        # Co-occurrence is a sentence-level signal.  The old block-level pairing
        # connected every bold fragment in a paragraph, which produced noisy
        # "one phrase" clusters.  Here only up to four distinct entities from
        # the same sentence are connected.
        unique = tuple(dict.fromkeys(mentioned))
        for sentence in _sentences(block.text):
            present = [
                entity_id
                for entity_id in unique
                if _contains_label(sentence, labels.get(entity_id, ""))
            ][:4]
            for index, first in enumerate(present):
                for second in present[index + 1 :]:
                    left, right = sorted((first, second))
                    add_edge(left, right, "co_occurs", "в одном предложении")

    for block in parsed.blocks:
        if block.kind == "heading":
            level = block.level or 1
            while section_stack and (section_stack[-1].level or 1) >= level:
                section_stack.pop()
            parent_id = document_id
            if section_stack:
                parent_id = f"section:{section_stack[-1].key}"
            section_id = f"section:{block.key}"
            section = add_node(
                GraphNode(
                    id=section_id,
                    kind="section",
                    label=block.text,
                    detail=" / ".join(block.heading_path),
                    level=level,
                )
            )
            if section is not None:
                add_edge(parent_id, section.id, "contains", f"уровень {level}")
                section_stack.append(block)
                current_section_id = section.id
                block_section[block.key] = section.id
                add_mentions(section.id, block)
            continue

        source_id = current_section_id or document_id
        block_section[block.key] = source_id
        add_mentions(source_id, block)

    for citation in citations:
        source = sources.get(citation.source_id) if citation.source_id else None
        if source is not None:
            label = f"[{citation.number}] {source.title}"
            detail = "источник добавлен"
        else:
            label = f"[{citation.number}] источник не добавлен"
            detail = "будущая ссылка"
        reference = add_node(
            GraphNode(
                id=f"reference:cite:{citation.number}",
                kind="reference",
                label=label,
                detail=detail,
                status=citation.status,
            )
        )
        if reference is not None:
            add_edge(
                block_section.get(citation.block_key, document_id),
                reference.id,
                "cites",
                f"[{citation.number}]",
            )

    known = set(nodes)
    clean_edges = tuple(
        edge for edge in edges if edge.source in known and edge.target in known
    )
    return DocumentGraph(
        path=path,
        title=title or parsed.title,
        nodes=tuple(nodes.values()),
        edges=clean_edges,
    )


# ---------------------------------------------------------------------------
# Deterministic layered layout for server-side SVG rendering
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GraphNodeLayout:
    node: GraphNode
    x: float
    y: float
    width: float
    height: float


@dataclass(frozen=True, slots=True)
class GraphEdgeLayout:
    edge: GraphEdge
    x1: float
    y1: float
    x2: float
    y2: float


@dataclass(frozen=True, slots=True)
class GraphLayout:
    width: float
    height: float
    nodes: tuple[GraphNodeLayout, ...]
    edges: tuple[GraphEdgeLayout, ...]


def _layer_for(node: GraphNode) -> int:
    if node.kind == "document":
        return 0
    if node.kind == "section":
        return 1 + min(max(node.level - 1, 0), 5)
    if node.kind == "entity":
        return 7
    return 8


def _box_for(node: GraphNode) -> tuple[float, float]:
    if node.kind == "document":
        return 220.0, 44.0
    if node.kind == "section":
        return 200.0, 38.0
    if node.kind == "reference":
        return 170.0, 32.0
    return 180.0, 32.0


def layout_graph(graph: DocumentGraph) -> GraphLayout:
    """Place nodes in deterministic layers; suitable for a simple SVG."""

    layers: dict[int, list[GraphNode]] = {}
    for node in graph.nodes:
        layers.setdefault(_layer_for(node), []).append(node)

    max_rows = max((len(items) for items in layers.values()), default=1)
    height = max(520.0, 120.0 + max_rows * 56.0)
    width = 100.0 + 9 * 190.0
    positions: dict[str, GraphNodeLayout] = {}

    for layer, items in sorted(layers.items()):
        x = 90.0 + layer * 190.0
        count = len(items)
        for index, node in enumerate(items):
            if count == 1:
                y = height / 2
            else:
                y = 70.0 + index * (height - 140.0) / (count - 1)
            box_width, box_height = _box_for(node)
            positions[node.id] = GraphNodeLayout(
                node=node,
                x=x,
                y=y,
                width=box_width,
                height=box_height,
            )

    edge_layouts: list[GraphEdgeLayout] = []
    for edge in graph.edges:
        source = positions.get(edge.source)
        target = positions.get(edge.target)
        if source is None or target is None:
            continue
        edge_layouts.append(
            GraphEdgeLayout(
                edge=edge,
                x1=source.x,
                y1=source.y,
                x2=target.x,
                y2=target.y,
            )
        )

    return GraphLayout(
        width=width,
        height=height,
        nodes=tuple(positions.values()),
        edges=tuple(edge_layouts),
    )
