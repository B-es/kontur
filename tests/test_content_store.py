from __future__ import annotations

from pathlib import Path

import pytest

from kontur.content.service import ContentProject


def _write(root: Path, name: str, content: str) -> None:
    path = root / "documents" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def test_scan_then_save_confirm_and_impact(tmp_path: Path) -> None:
    _write(tmp_path, "Курсовая/Введение.md", "# Введение\n\nКратко о работе.\n")
    _write(tmp_path, "Курсовая/Глава.md", "# Глава\n\nТочность метода 0.80.\n")
    project = ContentProject(tmp_path)

    scan = project.scan()
    assert scan.indexed == 2
    assert scan.updated == 0
    assert project.store.count_documents() == 2
    assert project.summary_documents() == ["Курсовая/Введение.md"]

    saved = project.save_document("Курсовая/Глава.md", "# Глава\n\nТочность метода 0.90.\n")
    assert saved.created is False
    assert (tmp_path / "documents" / "Курсовая/Глава.md").read_text(encoding="utf-8") == "# Глава\n\nТочность метода 0.90.\n"
    assert len(saved.changes) == 1
    change = saved.changes[0]
    assert change.change_type == "result_changed"
    assert change.status == "pending"

    confirmed, impacts = project.decide_change(change.id, "confirmed")
    assert confirmed.status == "confirmed"
    assert len(impacts) == 1
    assert impacts[0].target_path == "Курсовая/Введение.md"
    assert impacts[0].relation == "summarizes"
    assert impacts[0].source_path == "Курсовая/Глава.md"
    assert project.store.count_changes("pending") == 0
    assert len(project.list_impacts(status="open")) == 1

    with pytest.raises(KeyError):
        project.decide_change(change.id, "confirmed")


def test_heading_rename_is_one_change_and_reverts(tmp_path: Path) -> None:
    _write(tmp_path, "chapter.md", "# Старое имя\n\nАбзац под заголовком.\n")
    project = ContentProject(tmp_path)
    project.scan()

    saved = project.save_document("chapter.md", "# Новое имя\n\nАбзац под заголовком.\n")
    assert len(saved.changes) == 1
    assert saved.changes[0].change_type == "structural"
    assert saved.changes[0].old_text == "Старое имя"

    change, reverted = project.reject_change(saved.changes[0].id)
    assert change.status == "rejected"
    assert reverted is True
    assert (tmp_path / "documents" / "chapter.md").read_text(encoding="utf-8") == "# Старое имя\n\nАбзац под заголовком.\n"


def test_added_chapter_and_body_is_one_change_and_reverts(tmp_path: Path) -> None:
    original = "# Глава\n\nВступление.\n"
    _write(tmp_path, "chapter.md", original)
    project = ContentProject(tmp_path)
    project.scan()

    changed = original + "\n# Новая глава\n\nПервый абзац.\n\nВторой абзац.\n"
    saved = project.save_document("chapter.md", changed)
    assert len(saved.changes) == 1
    change = saved.changes[0]
    assert change.change_type == "structural"
    assert change.summary.startswith("Добавлен раздел")
    assert "Первый абзац." in change.new_source
    assert "Второй абзац." in change.new_source
    assert change.new_source.count("# Новая глава") == 1

    rejected, reverted = project.reject_change(change.id)
    assert rejected.status == "rejected"
    assert reverted is True
    assert (tmp_path / "documents" / "chapter.md").read_text(encoding="utf-8") == original


def test_multiline_reject_restores_original_line_breaks(tmp_path: Path) -> None:
    original = "# Глава\n\nПервая строка.\nВторая строка.\n"
    changed = "# Глава\n\nПервая строка.\nВторая строка изменена.\n"
    _write(tmp_path, "chapter.md", original)
    project = ContentProject(tmp_path)
    project.scan()

    saved = project.save_document("chapter.md", changed)
    assert len(saved.changes) == 1
    change, reverted = project.reject_change(saved.changes[0].id)
    assert change.status == "rejected"
    assert reverted is True
    assert (tmp_path / "documents" / "chapter.md").read_text(encoding="utf-8") == original


def test_second_save_supersedes_stale_pending(tmp_path: Path) -> None:
    _write(tmp_path, "chapter.md", "# Глава\n\nВерсия 1.\n")
    project = ContentProject(tmp_path)
    project.scan()

    first = project.save_document("chapter.md", "# Глава\n\nВерсия 2.\n")
    assert len(first.changes) == 1
    first_id = first.changes[0].id

    second = project.save_document("chapter.md", "# Глава\n\nВерсия 3.\n")
    assert len(second.changes) == 1
    old = project.store.get_change(first_id)
    assert old is not None
    assert old.status == "superseded"
    assert project.store.count_changes("pending") == 1


def test_rejected_change_creates_no_impact(tmp_path: Path) -> None:
    _write(tmp_path, "intro.md", "# Введение\n\nКратко.\n")
    _write(tmp_path, "chapter.md", "# Глава\n\nПервая формулировка.\n")
    project = ContentProject(tmp_path)
    project.scan()

    saved = project.save_document("chapter.md", "# Глава\n\nСовсем другая формулировка.\n")
    change = saved.changes[0]
    rejected, impacts = project.decide_change(change.id, "rejected")
    assert rejected.status == "rejected"
    assert impacts == ()
    assert project.list_impacts(status="all") == []
    assert (tmp_path / "documents" / "chapter.md").read_text(encoding="utf-8") == "# Глава\n\nПервая формулировка.\n"


def test_unchanged_save_is_idempotent(tmp_path: Path) -> None:
    _write(tmp_path, "chapter.md", "# Глава\n\nТекст.\n")
    project = ContentProject(tmp_path)
    project.scan()
    result = project.save_document("chapter.md", "# Глава\n\nТекст.\n")
    assert result.changes == ()
    assert result.created is False
    assert project.store.count_changes() == 0


def test_new_document_has_no_candidates(tmp_path: Path) -> None:
    project = ContentProject(tmp_path)
    result = project.save_document("chapter.md", "# Глава\n\nТекст.\n")
    assert result.created is True
    assert result.changes == ()
    assert project.store.count_documents() == 1


def test_unsupported_extension_is_rejected(tmp_path: Path) -> None:
    project = ContentProject(tmp_path)
    with pytest.raises(ValueError):
        project.save_document("chapter.txt", "текст")


def test_scan_ignores_readme_and_test_junk(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("# README\n", encoding="utf-8")
    junk_dir = tmp_path / "tests" / "_tmp"
    junk_dir.mkdir(parents=True)
    (junk_dir / "junk.md").write_text("# junk\n", encoding="utf-8")
    _write(tmp_path, "intro.md", "# Введение\n\nКратко.\n")

    project = ContentProject(tmp_path)
    scan = project.scan()
    assert scan.indexed == 1
    assert [document.path for document in project.list_documents()] == ["intro.md"]


def test_resolve_impact(tmp_path: Path) -> None:
    _write(tmp_path, "Курсовая/Введение.md", "# Введение\n")
    _write(tmp_path, "Курсовая/Глава.md", "# Глава\n\nСтарое.\n")
    project = ContentProject(tmp_path)
    project.scan()
    change = project.save_document("Курсовая/Глава.md", "# Глава\n\nНовое.\n").changes[0]
    _, impacts = project.decide_change(change.id, "confirmed")
    resolved = project.resolve_impact(impacts[0].id)
    assert resolved.status == "resolved"
    assert project.list_impacts(status="open") == []


def test_monolith_internal_impact_and_source_check(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "Статья.md",
        "# Введение\n\nО работе.\n\n# Глава\n\nТочность 0.80.\n\n# Заключение\n\nИтог.\n",
    )
    project = ContentProject(tmp_path)
    project.scan()
    change = project.save_document(
        "Статья.md",
        "# Введение\n\nО работе.\n\n# Глава\n\nТочность 0.90.\n\n# Заключение\n\nИтог.\n",
    ).changes[0]
    _, impacts = project.decide_change(change.id, "confirmed")

    assert {impact.target_heading for impact in impacts} == {"Введение", "Заключение"}
    assert all(impact.target_path == "Статья.md" for impact in impacts)
    assert all(impact.source_path == "Статья.md" for impact in impacts)
    assert all(impact.source_ok for impact in impacts)
    assert all("подтверждена" in impact.source_message for impact in impacts)

    # A later edit of the same document makes the stored source link stale.
    project.save_document(
        "Статья.md",
        "# Введение\n\nО работе.\n\n# Глава\n\nТочность 0.95.\n\n# Заключение\n\nИтог.\n",
    )
    checked = project.list_impacts(status="open")
    assert all(impact.source_ok for impact in checked)
    assert all("изменён" in impact.source_message for impact in checked)


def test_works_group_and_monolith(tmp_path: Path) -> None:
    _write(tmp_path, "Курсовая/Введение.md", "# Введение\n\nКратко.\n")
    _write(tmp_path, "Курсовая/Глава.md", "# Глава\n\nТекст.\n")
    _write(tmp_path, "Статья.md", "# Статья\n\nТекст.\n")
    project = ContentProject(tmp_path)
    project.scan()

    works = {work.key: work for work in project.list_works()}
    assert works["Курсовая"].kind == "group"
    assert works["Курсовая"].title == "Курсовая"
    assert works["Курсовая"].summary_documents == ("Курсовая/Введение.md",)
    assert works["Статья.md"].kind == "monolith"
    assert project.work_for("Курсовая/Глава.md") == works["Курсовая"]

    created_group = project.create_work("Новая работа", "group")
    assert created_group.kind == "group"
    assert (tmp_path / "documents" / "Новая работа" / "Введение.md").exists()

    created_monolith = project.create_work("Новая статья", "monolith")
    assert created_monolith.kind == "monolith"
    assert (tmp_path / "documents" / "Новая статья.md").exists()
