from __future__ import annotations

from kontur.content.parser import block_map, parse_markdown
from kontur.content.registry import DEFAULT_REGISTRY


def test_parse_markdown_structure_and_title() -> None:
    content = """---
title: Демо работа
---

# Введение

Первый абзац.

## Подраздел

- пункт один
- пункт два

> цитата

```python
print(1)
```

| A | B |
|---|---|
| 1 | 2 |
"""
    parsed = parse_markdown(content, "intro.md")
    assert parsed.title == "Демо работа"
    kinds = [block.kind for block in parsed.blocks]
    assert "heading" in kinds
    assert "paragraph" in kinds
    assert "list" in kinds
    assert "quote" in kinds
    assert "code" in kinds
    assert "table" in kinds
    headings = [block.text for block in parsed.headings]
    assert headings == ["Введение", "Подраздел"]
    paragraph = next(block for block in parsed.blocks if block.text == "Первый абзац.")
    assert paragraph.heading_path == ("Введение",)
    assert paragraph.heading_label == "Введение"
    keys = list(block_map(parsed))
    assert len(keys) == len(set(keys))


def test_parser_stable_keys_for_unchanged_prefix() -> None:
    first = parse_markdown("# A\n\nПервый абзац.\n", "a.md")
    second = parse_markdown("# A\n\nПервый абзац.\n\nВторой абзац.\n", "a.md")
    first_keys = {block.key for block in first.blocks}
    second_keys = {block.key for block in second.blocks}
    assert first_keys <= second_keys


def test_heading_rename_keeps_child_block_keys() -> None:
    first = parse_markdown("# Старое имя\n\nАбзац под заголовком.\n", "a.md")
    second = parse_markdown("# Новое имя\n\nАбзац под заголовком.\n", "a.md")
    first_keys = {block.key for block in first.blocks}
    second_keys = {block.key for block in second.blocks}
    assert first_keys == second_keys


def test_markdown_registry_renders_html() -> None:
    assert DEFAULT_REGISTRY.supports("chapter.md")
    assert DEFAULT_REGISTRY.supports("chapter.markdown")
    assert not DEFAULT_REGISTRY.supports("chapter.txt")
    html = DEFAULT_REGISTRY.render("chapter.md", "# Заголовок\n\nТекст **жирный**.")
    assert "<h1>" in html
    assert "<strong>" in html
