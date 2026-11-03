from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kontur.content.service import ContentProject
from kontur.domain.auth import User
from kontur.web.app import create_app


def _actor(user: User) -> dict[str, object]:
    return {"sub": user.id, "login": user.login, "role": user.role}


def _users() -> tuple[User, User, User]:
    student = User(1, "student", "author", "Студент", "2026-01-01T00:00:00Z")
    first = User(2, "first", "mentor", "Первый руководитель", "2026-01-01T00:00:00Z")
    second = User(3, "second", "mentor", "Второй руководитель", "2026-01-01T00:00:00Z")
    return student, first, second


def test_supervision_modes_members_and_permissions(tmp_path: Path) -> None:
    project = ContentProject(tmp_path)
    student, first, second = _users()
    work = project.create_work("Курсовая", "group", actor=_actor(student))

    assert project.can_manage_work(work.key, _actor(student))
    assert project.work_members(work.key)[0].role == "author"

    project.add_supervisor(
        work.key, first.id, first.login, permissions=("comment",), actor=_actor(student)
    )
    project.add_supervisor(
        work.key, second.id, second.login, permissions=("comment", "edit"), actor=_actor(student)
    )
    members = project.work_members(work.key)
    assert len(members) == 3
    assert project.work_settings(work.key).mode == "advisory"
    assert project.can_edit_document(f"{work.key}/Введение.md", _actor(first)) is False
    assert project.can_edit_document(f"{work.key}/Введение.md", _actor(second)) is True

    with pytest.raises(PermissionError):
        project.set_supervision_mode(work.key, "approval", actor=_actor(student))

    project.set_supervision_mode(work.key, "approval", actor=_actor(first))
    assert project.work_settings(work.key).mode == "approval"
    assert project.required_roles(work.key) == ("mentor",)


def test_supervisor_edit_authorship_and_comments(tmp_path: Path) -> None:
    project = ContentProject(tmp_path)
    student, first, second = _users()
    work = project.create_work("Курсовая", "group", actor=_actor(student))
    project.add_supervisor(
        work.key, first.id, first.login, permissions=("comment",), actor=_actor(student)
    )
    project.add_supervisor(
        work.key, second.id, second.login, permissions=("comment", "edit"), actor=_actor(student)
    )
    project.set_supervision_mode(work.key, "approval", actor=_actor(first))

    path = f"{work.key}/Введение.md"
    before = max(project.document_versions(path), key=lambda item: item.version)
    project.save_document(
        path,
        "# Введение\n\nУточнённый текст руководителем.\n",
        actor=_actor(second),
        publish=True,
    )

    latest = max(project.document_versions(path), key=lambda item: item.version)
    assert latest.version > before.version
    assert latest.author_login == second.login
    assert latest.actor_role == "mentor"
    assert not project.store.list_changes(doc_path=path, status="pending")

    comment = project.add_version_comment(
        path, latest.version, "Проверьте формулировку.", actor=_actor(first)
    )
    assert project.version_comments(path, latest.version)[0].body == "Проверьте формулировку."
    project.collab.resolve_comment(comment.id)
    assert project.version_comments(path, latest.version)[0].status == "resolved"


def test_new_supervisor_sees_history(tmp_path: Path) -> None:
    project = ContentProject(tmp_path)
    student, first, second = _users()
    work = project.create_work("Курсовая", "group", actor=_actor(student))
    project.save_document(
        f"{work.key}/Введение.md",
        "# Введение\n\nЧерновик.\n",
        actor=_actor(student),
    )
    project.add_supervisor(
        work.key, first.id, first.login, permissions=("comment",), actor=_actor(student)
    )
    first_history = project.work_history(work.key)
    project.add_supervisor(
        work.key, second.id, second.login, permissions=("comment",), actor=_actor(student)
    )
    second_history = project.work_history(work.key)

    assert second_history["versions"]
    assert len(second_history["versions"]) >= len(first_history["versions"])
    assert project.can_view_work(work.key, _actor(second)) is True


def _login(client: TestClient, login: str, password: str) -> None:
    response = client.post(
        "/login",
        data={"login": login, "password": password, "next": "/"},
        follow_redirects=False,
    )
    assert response.status_code == 303


def test_admin_corpus_and_science_guard(tmp_path: Path) -> None:
    app = create_app(tmp_path, auth=True)
    app.state.auth.add_user("admin", "secret", role="admin")
    app.state.auth.add_user("student", "secret", role="author")
    client = TestClient(app)

    _login(client, "student", "secret")
    assert client.get("/science").status_code == 403
    assert client.get("/admin/corpus").status_code == 403

    client.cookies.clear()
    _login(client, "admin", "secret")
    assert client.get("/science").status_code == 200
    corpus = client.get("/admin/corpus")
    assert corpus.status_code == 200
    assert "Сбор корпуса" in corpus.text
