from __future__ import annotations

import json
import logging
import zipfile
from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient

from kontur.content.docx_export import PRESETS, export_docx
from kontur.content.export import build_project_zip
from kontur.content.parser import parse_markdown
from kontur.domain.logging import configure_logging
from kontur.web.app import create_app


def _docx_xml(data: bytes) -> str:
    with zipfile.ZipFile(BytesIO(data)) as archive:
        return archive.read("word/document.xml").decode("utf-8")


def test_docx_export_uses_section_breaks_and_templates() -> None:
    parsed = parse_markdown("# Тест\n\nПервый абзац.\n\n## Раздел\n\n- один\n- два\n", "test.md")
    data = export_docx(parsed, template=PRESETS["gost"], author="Иван")
    xml = _docx_xml(data)
    assert "w:sectPr" in xml
    assert 'w:type w:val="nextPage"' in xml
    assert "TOC" in xml
    assert "Тест" in xml
    assert "Иван" in xml


def test_project_zip_has_manifest_and_checksums(tmp_path: Path) -> None:
    (tmp_path / "documents").mkdir()
    (tmp_path / "documents" / "chapter.md").write_text("# Глава\n", encoding="utf-8")
    (tmp_path / ".kontur").mkdir()
    (tmp_path / ".kontur" / "marker.txt").write_text("ok", encoding="utf-8")
    data = build_project_zip(tmp_path)
    with zipfile.ZipFile(BytesIO(data)) as archive:
        names = set(archive.namelist())
        assert "manifest.json" in names
        assert "documents/chapter.md" in names
        assert ".kontur/marker.txt" in names
        manifest = json.loads(archive.read("manifest.json"))
    assert any(item["path"] == "documents/chapter.md" for item in manifest["files"])
    assert all(len(item["sha256"]) == 64 for item in manifest["files"])


def test_logging_writes_jsonl_with_request_id(tmp_path: Path) -> None:
    log_path = tmp_path / "kontur.jsonl"
    configure_logging(level="INFO", json_logs=True, log_file=log_path)
    logging.getLogger("kontur.test").info("hello")
    for handler in logging.getLogger().handlers:
        handler.flush()
    payload = json.loads(log_path.read_text(encoding="utf-8").splitlines()[-1])
    assert payload["message"] == "hello"
    assert "request_id" in payload
    for handler in list(logging.getLogger().handlers):
        logging.getLogger().removeHandler(handler)
        handler.close()


def _login(client: TestClient, login: str, password: str) -> None:
    response = client.post(
        "/login",
        data={"login": login, "password": password, "next": "/"},
        follow_redirects=False,
    )
    assert response.status_code == 303


def test_admin_corpus_page_and_export(tmp_path: Path) -> None:
    app = create_app(tmp_path, auth=True)
    app.state.auth.add_user("admin", "secret", role="admin")
    client = TestClient(app)
    _login(client, "admin", "secret")

    page = client.get("/admin/corpus")
    assert page.status_code == 200
    assert "Сбор корпуса" in page.text
    assert "Скачать ZIP" in page.text

    archive = client.get("/admin/corpus/export")
    assert archive.status_code == 200
    assert archive.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(BytesIO(archive.content)) as zipped:
        assert "manifest.json" in zipped.namelist()
