from __future__ import annotations

from pathlib import Path

from kontur.cli import main


def _write(root: Path, name: str, content: str) -> None:
    path = root / "documents" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def test_content_scan_cli_reports_candidate(tmp_path: Path, capsys) -> None:
    _write(tmp_path, "intro.md", "# Введение\n\nКратко.\n")
    _write(tmp_path, "chapter.md", "# Глава\n\nТочность 0.80.\n")

    assert main(["content-scan", "--root", str(tmp_path)]) == 0
    first = capsys.readouterr().out
    assert "indexed:   2" in first

    _write(tmp_path, "chapter.md", "# Глава\n\nТочность 0.90.\n")
    assert main(["content-scan", "--root", str(tmp_path)]) == 0
    second = capsys.readouterr().out
    assert "changes:   1" in second
    assert "0.90" in second
    assert "->" in second
