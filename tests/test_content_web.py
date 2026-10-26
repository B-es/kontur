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

    response = _create(client, "intro.md", "# Введение\n\nКратко о работе.\n")
    assert response.status_code == 303
    assert response.headers["location"].startswith("/documents/intro.md")

    response = _create(client, "chapter.md", "# Глава\n\nТочность 0.80.\n")
    assert response.status_code == 303

    edit = client.post(
        "/documents/chapter.md/edit",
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
    assert impacts[0].target_path == "intro.md"

    impacts_page = client.get("/impacts")
    assert impacts_page.status_code == 200
    assert "intro.md" in impacts_page.text
    assert (tmp_path / "documents" / "chapter.md").read_text(encoding="utf-8") == "# Глава\n\nТочность 0.90.\n"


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
