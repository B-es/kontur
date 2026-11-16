from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from kontur.web.app import create_app


def _client(tmp_path: Path) -> TestClient:
    app = create_app(tmp_path, auth=True)
    app.state.auth.add_user("admin", "secret", role="admin")
    client = TestClient(app)
    response = client.post(
        "/login",
        data={"login": "admin", "password": "secret", "next": "/"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    return client


def test_science_pages_render(tmp_path: Path) -> None:
    client = _client(tmp_path)
    for path in (
        "/science",
        "/science/novelty",
        "/science/comparison",
        "/science/evidence",
        "/science/compliance",
    ):
        response = client.get(path)
        assert response.status_code == 200, path
        assert "Научная новизна" in response.text
        assert "Наука" in response.text


def test_science_api_shape(tmp_path: Path) -> None:
    payload = _client(tmp_path).get("/api/science").json()
    assert len(payload["novelty"]) == 4
    assert len(payload["hypotheses"]) == 4
    assert len(payload["advantages"]) == 6
    assert payload["benchmark"]["h1"]["events"] >= 30
    assert payload["compliance"]["percent"] == 100
    assert payload["compliance"]["total"] == 49


def test_science_comparison_contains_honest_synthetic_note(tmp_path: Path) -> None:
    text = _client(tmp_path).get("/science/comparison").text
    assert "синтетическом" in text
    assert "H1. OCEL против плоского XES" in text
    assert "weighted_auc" not in text


def test_science_compliance_matrix_mentions_all_sections(tmp_path: Path) -> None:
    text = _client(tmp_path).get("/science/compliance").text
    for code in ("S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8", "NFR"):
        assert code in text


def test_science_overview_has_status_table(tmp_path: Path) -> None:
    text = _client(tmp_path).get("/science").text
    assert "Чего не хватает" in text
    assert "Следующий шаг" in text
    assert "Демо-стенд" in text
    assert "демо-стенд ≠ пилот" in text
