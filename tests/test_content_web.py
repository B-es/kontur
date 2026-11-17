from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from kontur.web.app import create_app


def _client(tmp_path: Path) -> tuple[TestClient, object]:
    app = create_app(tmp_path)
    return TestClient(app), app.state.project


def _create(client: TestClient, path: str, content: str):
    return client.post(
        "/documents/new",
        data={"path": path, "content": content},
        follow_redirects=False,
    )


def test_health_and_documents_page(tmp_path: Path) -> None:
    client, _ = _client(tmp_path)
    assert client.get("/health").json()["status"] == "ok"
    assert client.get("/documents").status_code == 200


def test_create_edit_confirm_and_impact_flow(tmp_path: Path) -> None:
    client, project = _client(tmp_path)
    assert client.get("/documents/new").status_code == 200

    response = _create(client, "Курсовая/Введение.md", "# Введение\n\nКратко о работе.\n")
    assert response.status_code == 303
    assert response.headers["location"].startswith("/documents/")

    response = _create(client, "Курсовая/Глава.md", "# Глава\n\nТочность 0.80.\n")
    assert response.status_code == 303

    edit = client.post(
        "/documents/Курсовая/Глава.md/edit",
        data={"content": "# Глава\n\nТочность 0.90.\n"},
        follow_redirects=False,
    )
    assert edit.status_code == 303
    assert edit.headers["location"].startswith("/changes?status=pending")

    changes = project.list_changes(status="pending")
    assert len(changes) == 1
    change_id = changes[0].id
    page = client.get(f"/changes/{change_id}")
    assert page.status_code == 200
    assert "0.90" in page.text

    confirmed = client.post(f"/changes/{change_id}/confirm", follow_redirects=False)
    assert confirmed.status_code == 303
    impacts = project.list_impacts(status="open")
    assert len(impacts) == 1
    assert impacts[0].target_path == "Курсовая/Введение.md"

    impacts_page = client.get("/impacts")
    assert impacts_page.status_code == 200
    assert "Курсовая/Введение.md" in impacts_page.text
    assert (tmp_path / "documents" / "Курсовая/Глава.md").read_text(encoding="utf-8") == "# Глава\n\nТочность 0.90.\n"


def test_reject_and_agents_and_scan_routes(tmp_path: Path) -> None:
    client, project = _client(tmp_path)
    _create(client, "intro.md", "# Введение\n")
    _create(client, "chapter.md", "# Глава\n\nПервая формулировка.\n")
    edit = client.post(
        "/documents/chapter.md/edit",
        data={"content": "# Глава\n\nДругая формулировка.\n"},
        follow_redirects=False,
    )
    assert edit.status_code == 303
    change = project.list_changes(status="pending")[0]
    rejected = client.post(f"/changes/{change.id}/reject", follow_redirects=False)
    assert rejected.status_code == 303
    assert project.list_impacts(status="all") == []
    assert (tmp_path / "documents" / "chapter.md").read_text(encoding="utf-8") == "# Глава\n\nПервая формулировка.\n"

    run = client.post("/agents/run", follow_redirects=False)
    assert run.status_code == 303
    agents_page = client.get("/agents")
    assert agents_page.status_code == 200
    assert "analyst" in agents_page.text
    assert "Цикл run_" in agents_page.text

    changes_page = client.get("/changes")
    assert "data-autosubmit" in changes_page.text

    scan = client.post("/scan", follow_redirects=False)
    assert scan.status_code == 303
    assert client.get("/documents/unknown.md").status_code == 404


def test_bulk_confirm_and_select_all(tmp_path: Path) -> None:
    client, project = _client(tmp_path)
    _create(client, "intro.md", "# Введение\n\nКратко.\n")
    _create(client, "chapter.md", "# Глава\n\nПервая формулировка.\n")
    assert client.post(
        "/documents/intro.md/edit",
        data={"content": "# Введение\n\nКратко и точно.\n"},
        follow_redirects=False,
    ).status_code == 303
    assert client.post(
        "/documents/chapter.md/edit",
        data={"content": "# Глава\n\nДругая формулировка.\n"},
        follow_redirects=False,
    ).status_code == 303

    pending = project.list_changes(status="pending")
    assert len(pending) == 2
    page = client.get("/changes?status=pending")
    assert 'name="change_ids"' in page.text
    assert 'id="select-all"' in page.text
    assert "Выбрать все" in page.text

    response = client.post(
        "/changes/bulk",
        data={
            "change_ids": [str(item.id) for item in pending],
            "decision": "approve",
            "next": "/changes?status=pending",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert project.list_changes(status="pending") == []
    assert all(
        project.store.get_change(item.id).status == "confirmed"  # type: ignore[union-attr]
        for item in pending
    )


def test_document_shows_citation_dots_and_recommendations(tmp_path: Path) -> None:
    client, _ = _client(tmp_path)
    _create(
        client,
        "Курсовая/Глава.md",
        "# Глава\n\nGraphRAG повышает точность [1].\n\n"
        "# Список литературы\n\n[1] GraphRAG: метод. 2024.\n",
    )
    page = client.get("/documents/Курсовая/Глава.md")
    assert page.status_code == 200
    assert "cite-dot cite-ok" in page.text
    assert "Источники и рекомендации" in page.text
    assert "GraphRAG: метод" in page.text


def test_changes_page_has_tabs_and_inline_detail(tmp_path: Path) -> None:
    client, project = _client(tmp_path)
    _create(client, "intro.md", "# Введение\n")
    _create(client, "chapter.md", "# Глава\n\nТочность 0.80.\n")
    client.post(
        "/documents/chapter.md/edit",
        data={"content": "# Глава\n\nТочность 0.90.\n"},
        follow_redirects=False,
    )
    change = project.list_changes(status="pending")[0]

    page = client.get("/changes")
    assert page.status_code == 200
    assert "change-tabs" in page.text
    assert "Неподтверждённые изменения" in page.text
    assert "Что изменилось" in page.text
    assert "Подтвердить" in page.text

    selected = client.get(f"/changes?change={change.id}")
    assert selected.status_code == 200
    assert f"#{change.id}" in selected.text
    assert "change-tab active" in selected.text

    confirmed = client.post(
        f"/changes/{change.id}/confirm",
        data={"next": "/changes?status=pending"},
        follow_redirects=False,
    )
    assert confirmed.status_code == 303
    assert confirmed.headers["location"].startswith("/changes?status=pending&message=")


def test_graph_renders_visible_nodes_and_cache_busted_css(tmp_path: Path) -> None:
    client, _ = _client(tmp_path)
    _create(
        client,
        "graph.md",
        "# Раздел\n\n**Термин** и [ссылка](other.md).\n\n## Подраздел\n\nЗначение 0.80.\n",
    )

    page = client.get("/documents/graph.md/graph")
    assert page.status_code == 200
    assert 'id="graph-data"' in page.text
    assert 'id="graph-positions"' in page.text
    assert 'id="graph-svg"' in page.text
    assert 'class="graph-stage"' in page.text
    assert "#8b5cf6" in page.text
    assert "#22c55e" in page.text
    assert "style.css?v=5" in page.text

    payload = client.get("/api/documents/graph.md/graph").json()
    assert payload["stats"]["nodes"] >= 4
    assert payload["stats"]["sections"] == 2


def test_works_routes_and_group_creation(tmp_path: Path) -> None:
    client, project = _client(tmp_path)
    page = client.get("/works")
    assert page.status_code == 200
    assert "Работы" in page.text

    created = client.post(
        "/works/new",
        data={"title": "Курсовая работа", "kind": "group"},
        follow_redirects=False,
    )
    assert created.status_code == 303
    assert created.headers["location"].startswith("/works/")

    works = project.list_works()
    group = next(work for work in works if work.title == "Курсовая работа")
    assert group.kind == "group"
    assert (tmp_path / "documents" / "Курсовая работа" / "Введение.md").exists()

    detail = client.get(f"/works/{group.key}")
    assert detail.status_code == 200
    assert "Курсовая работа" in detail.text
    assert "Введение.md" in detail.text

    new_doc = client.get(f"/documents/new?work={group.key}")
    assert new_doc.status_code == 200
    assert f'value="{group.key}/"' in new_doc.text

    monolith = client.post(
        "/works/new",
        data={"title": "Статья", "kind": "monolith"},
        follow_redirects=False,
    )
    assert monolith.status_code == 303
    assert (tmp_path / "documents" / "Статья.md").exists()

def test_local_mode_has_no_supervision_and_blocks_science(tmp_path: Path) -> None:
    app = create_app(tmp_path, local_mode=True)
    project = app.state.project
    work = project.create_work("Локальная работа", "monolith")
    client = TestClient(app)

    assert client.get(f"/works/{work.key}").status_code == 200
    page = client.get(f"/works/{work.key}").text
    assert "Локальный режим без надзора" in page
    assert "Добавить смотрящего" not in page
    assert client.get("/science").status_code == 403
    assert project.required_roles() == ("author",)

    path = f"{work.key}.md"
    project.save_document(path, "# Локальная работа\n\nПервый вариант.\n")
    project.save_document(path, "# Локальная работа\n\nВторой вариант.\n")
    pending = project.store.list_changes(status="pending", doc_path=path)
    assert pending
    response = client.post(
        f"/changes/{pending[0].id}/confirm",
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert project.store.get_change(pending[0].id).status == "confirmed"


def test_home_scan_form_does_not_autosubmit(tmp_path: Path) -> None:
    client, _ = _client(tmp_path)
    page = client.get("/")
    assert page.status_code == 200
    assert 'data-autosubmit="scan"' not in page.text
    assert 'action="/scan"' in page.text
    # POST-формы не должны автоматически отправляться: иначе redirect зацикливает страницу.
    assert 'form.method || "get"' in page.text
