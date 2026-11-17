from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kontur.content.parser import parse_markdown
from kontur.content.service import ContentProject
from kontur.content.sources import parse_bibliography
from kontur.web.app import create_app


def _project(tmp_path: Path) -> ContentProject:
    return ContentProject(tmp_path)


def _write(project: ContentProject, path: str, content: str) -> None:
    project.save_document(path, content)


def test_bibliography_citations_and_recommendations(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(
        project,
        "Статья.md",
        "# Введение\n\n"
        "GraphRAG повышает точность [1]. Утверждение без источника [2].\n\n"
        "# Список литературы\n\n"
        "[1] GraphRAG: метод. 2024. https://example.org/graphrag\n",
    )

    sources = project.list_sources("Статья.md")
    assert len(sources) == 1
    assert sources[0].number == 1
    assert "GraphRAG" in sources[0].title
    assert sources[0].url == "https://example.org/graphrag"

    citations = project.store.list_citations("Статья.md")
    assert {citation.number: citation.status for citation in citations} == {
        1: "resolved",
        2: "missing",
    }

    recommendations = project.document_recommendations("Статья.md")
    kinds = {recommendation.kind for recommendation in recommendations}
    assert "source_added" in kinds
    assert "missing_source" in kinds

    annotated = project.annotate_document("Статья.md")
    assert annotated is not None
    assert "cite-dot cite-ok" in annotated["html"]
    assert "cite-dot cite-missing" in annotated["html"]
    assert 'data-citation="1"' in annotated["html"]
    assert annotated["missing"] == 1

    graph = project.document_graph("Статья.md")
    assert graph is not None
    refs = {node.id: node for node in graph.nodes if node.kind == "reference"}
    assert refs["reference:cite:1"].status == "resolved"
    assert refs["reference:cite:2"].status == "missing"


def test_manual_source_resolves_citation_and_is_preferred(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "Статья.md", "# Введение\n\nGraphRAG повышает точность [1].\n")

    citations = project.store.list_citations("Статья.md")
    assert citations[0].status == "missing"

    source = project.add_source(
        "Статья.md",
        1,
        "GraphRAG: метод",
        url="https://example.org/graphrag",
        kind="web",
    )
    assert source.origin == "manual"

    citations = project.store.list_citations("Статья.md")
    assert citations[0].status == "resolved"
    assert citations[0].source_id == source.id
    assert project.source_for_number("Статья.md", 1).id == source.id


def test_annotation_does_not_nest_repeated_citation_markers(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(
        project,
        "Статья.md",
        "# Введение\n\nGraphRAG [1]. Ещё раз [1].\n\n"
        "# Список литературы\n\n[1] GraphRAG. 2024.\n",
    )

    annotated = project.annotate_document("Статья.md")
    assert annotated is not None
    html = str(annotated["html"])
    assert html.count('class="cite-dot') == 2
    assert html.count('data-citation="1"') == 2


def test_review_modes_author_mentor_both(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "Курсовая/Введение.md", "# Введение\n\nКратко.\n")
    _write(project, "Курсовая/Глава.md", "# Глава\n\nТочность 0.80.\n")
    _write(project, "Курсовая/Глава.md", "# Глава\n\nТочность 0.90.\n")

    change = project.list_changes(status="pending")[0]
    assert project.required_roles() == ("author",)
    confirmed = project.review_change(change.id, "author", "approve")
    assert confirmed.status == "confirmed"
    assert project.store.list_reviews(change.id)[0].reviewer_role == "author"

    project.save_config(replace(project.config, review_mode="both"))
    _write(project, "Курсовая/Глава.md", "# Глава\n\nТочность 0.95.\n")
    change = project.list_changes(status="pending")[0]
    pending = project.review_change(change.id, "author", "approve")
    assert pending.status == "pending"
    confirmed = project.review_change(change.id, "mentor", "approve")
    assert confirmed.status == "confirmed"

    project.save_config(replace(project.config, review_mode="mentor"))
    _write(project, "Курсовая/Глава.md", "# Глава\n\nТочность 0.97.\n")
    change = project.list_changes(status="pending")[0]
    with pytest.raises(ValueError):
        project.review_change(change.id, "author", "approve")
    assert project.review_change(change.id, "mentor", "approve").status == "confirmed"


def test_web_sources_and_settings(tmp_path: Path) -> None:
    app = create_app(tmp_path)
    client = TestClient(app)
    project = app.state.project
    _write(project, "Курсовая/Глава.md", "# Глава\n\nGraphRAG [1].\n")

    assert client.get("/sources").status_code == 200
    response = client.post(
        "/sources/new",
        data={
            "work_key": "Курсовая",
            "number": "1",
            "title": "GraphRAG: метод",
            "kind": "web",
            "url": "https://example.org/graphrag",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert project.list_sources("Курсовая")[0].origin == "manual"

    assert client.get("/settings").status_code == 200
    response = client.post(
        "/settings",
        data={"review_mode": "both", "mentor_name": "Иванов И. И."},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert project.config.review_mode == "both"
    assert project.config.mentor_name == "Иванов И. И."


def test_parse_source_list_numbers_urls_and_unnumbered_lines() -> None:
    from kontur.content.sources import parse_source_list

    drafts = parse_source_list(
        "[1] Иванов И. И. GraphRAG. 2024. https://example.org/a\n"
        "2. Петров П. П. Другая работа. 2023.\n"
        "Третья строка без номера.",
        work_key="Курсовая",
        doc_path="Курсовая/Глава.md",
    )
    assert [draft.number for draft in drafts] == [1, 2, 3]
    assert drafts[0].url == "https://example.org/a"
    assert drafts[0].origin == "manual"


def test_bulk_sources_web(tmp_path: Path) -> None:
    app = create_app(tmp_path)
    client = TestClient(app)
    project = app.state.project
    project.save_document("Курсовая/Глава.md", "# Глава\n\nТекст [1] и [2].\n")
    project.scan()

    response = client.post(
        "/sources/bulk",
        data={
            "work_key": "Курсовая",
            "doc_path": "Курсовая/Глава.md",
            "entries": (
                "[1] Иванов И. И. GraphRAG. 2024. https://example.org/a\n"
                "2. Петров П. П. Другая работа. 2023.\n"
            ),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    sources = project.list_sources("Курсовая")
    assert [source.number for source in sources] == [1, 2]
    assert sources[0].url == "https://example.org/a"
    assert all(source.origin == "manual" for source in sources)

def test_docx_to_markdown_basic():
    import io, zipfile
    from kontur.content.docx import docx_to_markdown
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr('word/document.xml', '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Hello DOCX</w:t></w:r></w:p></w:body></w:document>''')
    text = docx_to_markdown(buf.getvalue())
    assert 'Hello DOCX' in text

def test_bibliography_autoparse_banner_and_route(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(
        project,
        "Курсовая/Введение.md",
        "# Введение\n\nОбзор [1].\n\n# Список литературы\n\n[1] Иванов И. И. Название. 2024. https://example.org/a\n",
    )
    project.scan()
    rows = project.bibliography_documents("Курсовая")
    assert len(rows) == 1
    assert rows[0]["path"] == "Курсовая/Введение.md"
    assert rows[0]["count"] == 1

    app = create_app(tmp_path)
    client = TestClient(app)
    chooser = client.get("/sources")
    assert chooser.status_code == 200
    assert "У каждой работы свой реестр" in chooser.text

    page = client.get("/sources?work=Курсовая")
    assert page.status_code == 200
    assert "Автопарсер" in page.text
    assert "Импортировать" in page.text

    response = client.post(
        "/sources/autoparse",
        data={"work_key": "Курсовая"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "message=" in response.headers["location"]
    assert len(app.state.project.list_sources("Курсовая")) == 1

def test_bibliography_paragraph_heading_without_heading_style() -> None:
    parsed = parse_markdown(
        "# Статья\n\nТекст [1] и [2].\n\n"
        "Источники:\n\n"
        "1. Иванов И. И. Первый источник. 2024. https://example.org/a\n"
        "2. Петров П. П. Второй источник. 2023.\n"
    )
    drafts = parse_bibliography(parsed, work_key="Статья", doc_path="Статья.md")
    assert [draft.number for draft in drafts] == [1, 2]
    assert "Первый источник" in drafts[0].title

def test_docx_bibliography_with_plain_heading(tmp_path: Path) -> None:
    import io
    import zipfile

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
        '<w:p><w:r><w:t>Текст [1].</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>Источники:</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>1. Иванов И. И. Первый источник. 2024. https://example.org/a</w:t></w:r></w:p>'
        '</w:body></w:document>'
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", document_xml)
    path = tmp_path / "documents" / "Статья.docx"
    path.parent.mkdir(parents=True)
    path.write_bytes(buffer.getvalue())

    project = ContentProject(tmp_path)
    project.scan()
    assert len(project.list_sources()) == 1
    citations = project.store.list_citations("Статья.docx")
    assert citations and citations[0].status == "resolved"
