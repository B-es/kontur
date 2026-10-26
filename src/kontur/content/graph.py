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
NUMBER_RE = re.compile(
    r"(?<![\w])\d+(?:[.,]\d+)?(?:\s*(?:%|км|м|кг|г|ч|мин|с|дн|руб|тыс|млн))?(?![\w])",
    re.IGNORECASE,
)
ABBR_RE = re.compile(
    r"(?<![A-Za-zА-Яа-яЁё])(?:[A-ZА-ЯЁ]{2,}|[A-Za-z]+[A-Z][A-Za-z]*)(?![A-Za-zА-Яа-яЁё])"
)

MAX_NODES = 260
MAX_EDGES = 520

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
    "co_occurs": "рядом в тексте",
    "cites": "цитирует",
}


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


def _extract_items(text: str) -> list[tuple[str, str, str | None]]:
    """Return ``(label, detail, link_target)`` for explicit Markdown signals."""

    items: list[tuple[str, str, str | None]] = []
    seen: set[tuple[str, str, str | None]] = set()

    def add(label: str, detail: str, target: str | None = None) -> None:
        label = _clean_label(label)
        # Single-digit values are meaningful in academic text ("3 класса"),
        # while single-letter terms are usually markup noise.
        minimum = 1 if detail == "значение" else 2
        if len(label) < minimum or len(label) > 120:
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
    for match in NUMBER_RE.finditer(without_links):
        add(match.group(0), "значение")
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
        for label, detail, target in _extract_items(block.text):
            entity = add_node(
                GraphNode(
                    id=_stable_id("entity", label),
                    kind="entity",
                    label=label,
                    detail=detail,
                )
            )
            if entity is None:
                continue
            add_edge(source_id, entity.id, "mentions", detail)
            mentioned.append(entity.id)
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
                    add_edge(entity.id, reference.id, "links_to", target)

        unique = tuple(dict.fromkeys(mentioned))
        if 2 <= len(unique) <= 4:
            for index, first in enumerate(unique):
                for second in unique[index + 1 :]:
                    left, right = sorted((first, second))
                    add_edge(left, right, "co_occurs", "в одном блоке")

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
