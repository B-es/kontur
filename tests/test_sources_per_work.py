from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

from fastapi.testclient import TestClient

from kontur.web.app import create_app


def _client(tmp_path: Path) -> tuple[TestClient, object]:
    app = create_app(tmp_path)
    return TestClient(app), app.state.project


def test_sources_are_scoped_to_one_work_and_can_be_copied(tmp_path: Path) -> None:
    client, project = _client(tmp_path)
    first = project.create_work("Первая работа", "group")
    second = project.create_work("Вторая работа", "monolith")
    project.add_source(first.key, 1, "Первый источник", authors="Иванов", year="2025")
    project.add_source(first.key, 2, "Второй источник", authors="Петров", year="2024")

    chooser = client.get("/sources")
    assert chooser.status_code == 200
    assert "У каждой работы свой реестр" in chooser.text
    assert 'action="/sources/bulk"' not in chooser.text

    page = client.get(f"/sources?work={quote(first.key)}")
    assert page.status_code == 200
    assert "Первый источник" in page.text
    assert "Второй источник" in page.text
    assert "Реестр работы" in page.text
    assert project.list_sources(second.key) == []

    other = client.get(f"/sources?work={quote(second.key)}")
    assert other.status_code == 200
    assert "Первый источник" not in other.text

    source = project.list_sources(first.key)[0]
    copied = client.post(
        "/sources/copy",
        data={
            "source_ids": [str(source.id)],
            "source_work": first.key,
            "target_work": second.key,
        },
        follow_redirects=False,
    )
    assert copied.status_code == 303
    target_sources = project.list_sources(second.key)
    assert len(target_sources) == 1
    assert target_sources[0].title == "Первый источник"
    assert target_sources[0].origin == "copied"
    assert len(project.list_sources(first.key)) == 2


def test_copy_renumbers_when_target_number_is_busy(tmp_path: Path) -> None:
    client, project = _client(tmp_path)
    first = project.create_work("Первая", "group")
    second = project.create_work("Вторая", "monolith")
    project.add_source(first.key, 1, "Источник A")
    project.add_source(second.key, 1, "Источник B")
    source = project.list_sources(first.key)[0]

    response = client.post(
        "/sources/copy",
        data={
            "source_ids": [str(source.id)],
            "source_work": first.key,
            "target_work": second.key,
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    numbers = sorted(item.number for item in project.list_sources(second.key))
    assert numbers == [1, 2]
