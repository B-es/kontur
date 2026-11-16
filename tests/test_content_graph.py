from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from kontur.content.graph import build_document_graph, layout_graph
from kontur.content.parser import parse_markdown
from kontur.content.service import ContentProject
from kontur.web.app import create_app

DOCUMENT = """# Введение

Введение задаёт **цель** работы и использует `OCEL`.

## Метод

Метод опирается на **граф** и [стандарт OCEL](https://example.org/ocel).

```text
**служебный** `фрагмент`
```
"""


def _graph(text: str = DOCUMENT, path: str = "Глава.md"):
    parsed = parse_markdown(text, path)
    return build_document_graph(parsed, path, title="Глава")


def test_graph_extracts_sections_entities_and_references() -> None:
    graph = _graph()
    nodes = graph.node_map
    labels = {node.label for node in graph.nodes}

    assert {"Введение", "Метод", "цель", "OCEL", "граф", "стандарт OCEL"} <= labels
    assert any(node.kind == "document" for node in graph.nodes)
    assert len([node for node in graph.nodes if node.label == "OCEL"]) == 1
    assert any(node.kind == "reference" and node.label == "https://example.org/ocel" for node in graph.nodes)

    section_intro = next(node for node in graph.sections if node.label == "Введение")
    section_method = next(node for node in graph.sections if node.label == "Метод")
    relations = {(edge.source, edge.target, edge.relation) for edge in graph.edges}
    assert ("document", section_intro.id, "contains") in relations
    assert (section_intro.id, section_method.id, "contains") in relations
    assert any(edge.relation == "mentions" and edge.target == next(n.id for n in graph.nodes if n.label == "цель") for edge in graph.edges)
    assert any(edge.relation == "links_to" for edge in graph.edges)
    assert any(edge.relation == "co_occurs" for edge in graph.edges)
    assert all(edge.source in nodes and edge.target in nodes for edge in graph.edges)


def test_graph_extracts_values_quotes_and_abbreviations_from_plain_text() -> None:
    parsed = parse_markdown(
        "# Результаты\n\nВчера 21 км, сегодня 10, всего 3. Использован «критерий» и OCEL.\n",
        "Результаты.md",
    )
    graph = build_document_graph(parsed, "Результаты.md")
    labels = {node.label for node in graph.nodes}
    assert {"критерий", "OCEL"} <= labels
    assert "10" not in labels
    assert "3" not in labels
    assert not any(node.detail == "значение" for node in graph.nodes)
    assert any(node.detail == "сокращение" for node in graph.nodes)


def test_graph_ignores_code_blocks_and_supports_documents_without_headings() -> None:
    parsed = parse_markdown("```text\n**скрытый** `код`\n```\n\nТекст с **видимым** термином.\n", "Без заголовка.md")
    graph = build_document_graph(parsed, "Без заголовка.md")
    labels = {node.label for node in graph.nodes}
    assert "видимым" in labels
    assert "скрытый" not in labels
    assert "код" not in labels
    assert any(edge.source == "document" and edge.relation == "mentions" for edge in graph.edges)


def test_graph_json_and_layout_are_deterministic() -> None:
    graph = _graph()
    payload = graph.to_dict()
    assert payload["stats"]["nodes"] == len(graph.nodes)
    assert payload["stats"]["edges"] == len(graph.edges)
    assert all("kind_label" in node for node in payload["nodes"])
    assert all("relation_label" in edge for edge in payload["edges"])

    first = layout_graph(graph)
    second = layout_graph(graph)
    assert first == second
    assert first.width > 0 and first.height > 0
    assert len(first.nodes) == len(graph.nodes)
    assert len(first.edges) == len(graph.edges)
    assert all(node.width > 0 and node.height > 0 for node in first.nodes)


def test_graph_extracts_bare_urls_as_references() -> None:
    parsed = parse_markdown(
        "# Источники\n\nСпецификация: https://www.ocel-standard.org/ и https://pm4py.fit.fraunhofer.de/.\n",
        "Источники.md",
    )
    graph = build_document_graph(parsed, "Источники.md")
    references = {node.label for node in graph.references}
    assert "https://www.ocel-standard.org/" in references
    assert "https://pm4py.fit.fraunhofer.de/" in references
    assert any(edge.relation == "links_to" for edge in graph.edges)


def test_service_builds_graph_for_indexed_document(tmp_path: Path) -> None:
    (tmp_path / "documents").mkdir()
    (tmp_path / "documents" / "Введение.md").write_text(DOCUMENT, encoding="utf-8")
    project = ContentProject(tmp_path)
    project.scan()

    graph = project.document_graph("Введение.md")
    assert graph is not None
    assert graph.title == "Введение"
    assert graph.stats["sections"] >= 2
    assert project.document_graph("missing.md") is None


def test_web_graph_page_and_json_api(tmp_path: Path) -> None:
    client = TestClient(create_app(tmp_path))
    response = client.post(
        "/documents/new",
        data={"path": "Введение.md", "content": DOCUMENT},
        follow_redirects=False,
    )
    assert response.status_code == 303

    page = client.get("/documents/Введение.md/graph")
    assert page.status_code == 200
    assert "Граф сущностей и связей" in page.text
    assert "document-graph" in page.text
    assert "стандарт OCEL" in page.text

    api = client.get("/api/documents/Введение.md/graph")
    assert api.status_code == 200
    payload = api.json()
    assert payload["path"] == "Введение.md"
    assert payload["stats"]["nodes"] > 0
    assert any(edge["relation"] == "links_to" for edge in payload["edges"])

    missing = client.get("/api/documents/missing.md/graph")
    assert missing.status_code == 404
