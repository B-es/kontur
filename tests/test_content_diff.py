from __future__ import annotations

from kontur.content.diff import (
    HeuristicSemanticAnalyzer,
    create_semantic_analyzer,
    diff_document,
)
from kontur.content.parser import parse_markdown


def _blocks(content: str):
    return {block.key: block for block in parse_markdown(content, "chapter.md").blocks}


def _classify(old: str, new: str):
    old_block = next(block for block in parse_markdown(old, "chapter.md").blocks if block.kind == "paragraph")
    new_block = next(block for block in parse_markdown(new, "chapter.md").blocks if block.kind == "paragraph")
    return HeuristicSemanticAnalyzer().classify(old_block, new_block, "chapter.md")


def test_number_change_is_result_changed() -> None:
    draft = _classify("Точность метода 0.80.", "Точность метода 0.90.")
    assert draft.change_type == "result_changed"
    assert draft.severity == "high"
    assert "0.80" in draft.summary and "0.90" in draft.summary


def test_negation_change_is_claim_changed() -> None:
    draft = _classify("Метод работает устойчиво.", "Метод не работает устойчиво.")
    assert draft.change_type == "claim_changed"
    assert draft.severity == "high"


def test_scope_change_is_scope_changed() -> None:
    draft = _classify("Все студенты проходят практику.", "Некоторые студенты проходят практику.")
    assert draft.change_type == "scope_changed"


def test_modality_change_is_claim_changed() -> None:
    draft = _classify("Метод может дать прирост.", "Метод должен дать прирост.")
    assert draft.change_type == "claim_changed"


def test_cosmetic_change_is_low_severity() -> None:
    draft = _classify("Это очень важный вывод.", "Это очень важный вывод!")
    assert draft.change_type in {"cosmetic", "clarification"}
    assert draft.severity in {"low", "medium"}


def test_heading_change_is_structural() -> None:
    old = parse_markdown("# Введение\n", "chapter.md").headings[0]
    new = parse_markdown("# Введение в тему\n", "chapter.md").headings[0]
    draft = HeuristicSemanticAnalyzer().classify(old, new, "chapter.md")
    assert draft.change_type == "structural"


def test_heading_rename_is_not_added_and_deleted_blocks() -> None:
    old = "# Старое имя\n\nАбзац под заголовком.\n"
    new = "# Новое имя\n\nАбзац под заголовком.\n"
    drafts = diff_document(old, new, "chapter.md")
    assert len(drafts) == 1
    assert drafts[0].change_type == "structural"
    assert drafts[0].old_text == "Старое имя"
    assert drafts[0].new_text == "Новое имя"


def test_diff_document_reports_added_block() -> None:
    old = "# Глава\n\nСтарый абзац.\n"
    new = "# Глава\n\nСтарый абзац.\n\nНовый абзац.\n"
    drafts = diff_document(old, new, "chapter.md")
    assert [draft.change_type for draft in drafts] == ["structural"]
    assert "Добавлен блок" in drafts[0].summary


def test_diff_document_reports_deleted_block() -> None:
    old = "# Глава\n\nСтарый абзац.\n\nУдаляемый абзац.\n"
    new = "# Глава\n\nСтарый абзац.\n"
    drafts = diff_document(old, new, "chapter.md")
    assert [draft.change_type for draft in drafts] == ["structural"]
    assert "Удалён блок" in drafts[0].summary


def test_diff_document_detects_semantic_change() -> None:
    old = "# Глава\n\nВывод: метод снижает время на 10%.\n"
    new = "# Глава\n\nВывод: метод снижает время на 25%.\n"
    drafts = diff_document(old, new, "chapter.md")
    assert len(drafts) == 1
    assert drafts[0].change_type == "result_changed"
    assert drafts[0].doc_path == "chapter.md"


def test_inserted_paragraph_does_not_shift_following_blocks() -> None:
    old = "# Глава\n\nПервый абзац.\n\nВторой абзац.\n"
    new = "# Глава\n\nПервый абзац.\n\n[Полезная ссылка](https://example.com)\n\nВторой абзац.\n"
    drafts = diff_document(old, new, "chapter.md")
    assert len(drafts) == 1
    assert "Добавлен блок" in drafts[0].summary
    assert "Полезная ссылка" in drafts[0].new_source


def test_create_analyzer_defaults_to_heuristic(monkeypatch) -> None:
    monkeypatch.delenv("KONTUR_LLM_BASE_URL", raising=False)
    monkeypatch.delenv("KONTUR_LLM_MODEL", raising=False)
    analyzer = create_semantic_analyzer()
    assert analyzer.name == "heuristic"
