"""Extra coverage for S1-S8: auth web, HTTP adapter, batch CSV and CLI."""

from __future__ import annotations

import csv
import json

import httpx
from fastapi.testclient import TestClient

from kontur.adapters.platform_http import GitHubSource
from kontur.adapters.sqlite_store import SqliteStore
from kontur.cli import main
from kontur.domain.auth import AuthStore
from kontur.domain.bpmn import import_bpmn, import_pnml, write_pnml
from kontur.domain.normative import load_builtin_model
from kontur.domain.work import WorkSpec
from kontur.pipeline.conformance import conform_batch, write_conformance_csv
from kontur.pipeline.dataset import read_manifest, verify_dataset, write_dataset
from kontur.pipeline.normalize import build_ocel
from kontur.ports.git_source import RawCommit, RawFileChange
from kontur.web.app import create_app


def _commit(sha: str, stamp: str) -> RawCommit:
    return RawCommit(
        sha=sha,
        parents=(),
        author_name="Student",
        author_email="student@example.com",
        author_date=stamp,
        committer_date=stamp,
        message="change",
        files=(RawFileChange(path="chapter.md", old_path=None, change_type="modified"),),
    )


def test_auth_web_redirect_login_and_admin(tmp_path):
    root = tmp_path / "auth-root"
    (root / "documents").mkdir(parents=True)
    (root / "documents" / "a.md").write_text("# A\n", encoding="utf-8")
    AuthStore(root / ".kontur" / "users.sqlite").add_user(
        "admin", "secret", role="admin", display_name="Admin"
    )
    client = TestClient(create_app(root, auth=True))
    response = client.get("/documents", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")
    response = client.post(
        "/login",
        data={"login": "admin", "password": "secret", "next": "/documents"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert client.get("/documents").status_code == 200
    assert client.get("/admin/users").status_code == 200
    assert client.get("/health").headers["X-Request-ID"]
    assert client.get("/health", headers={"X-Request-ID": "trace-1"}).headers["X-Request-ID"] == "trace-1"


def test_conform_batch_isolates_a_bad_work(monkeypatch):
    log = build_ocel([_commit("e" * 40, "2026-01-01T00:00:00Z")], WorkSpec(key="bad", title="Bad"))
    model = load_builtin_model()

    import kontur.pipeline.conformance as conformance

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(conformance, "conform_work", boom)
    results = conform_batch(log, model)
    assert len(results) == 1
    assert results[0].fitness == 0.0
    assert results[0].error == "RuntimeError: boom"
    assert results[0].to_dict()["error"] == "RuntimeError: boom"


def test_github_adapter_pull_reviews_and_runs():
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/pulls"):
            return httpx.Response(
                200,
                json=[
                    {
                        "number": 7,
                        "title": "PR",
                        "state": "closed",
                        "user": {"login": "alice"},
                        "created_at": "2026-01-01T00:00:00Z",
                        "updated_at": "2026-01-02T00:00:00Z",
                        "merged_at": "2026-01-02T00:00:00Z",
                        "head": {"sha": "abc"},
                        "base": {"ref": "main"},
                        "html_url": "https://example/pr/7",
                    }
                ],
            )
        if path.endswith("/pulls/7/reviews"):
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 1,
                        "user": {"login": "bob"},
                        "state": "APPROVED",
                        "submitted_at": "2026-01-02T00:00:00Z",
                    }
                ],
            )
        if path.endswith("/pulls/7"):
            return httpx.Response(200, json={"head": {"sha": "abc"}})
        if path.endswith("/actions/runs"):
            return httpx.Response(
                200,
                json={"workflow_runs": [{"id": 3, "name": "CI", "status": "completed", "conclusion": "success"}]},
            )
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    source = GitHubSource("owner/repo", client=client)
    prs = list(source.pull_requests())
    assert len(prs) == 1 and prs[0].number == 7 and prs[0].merged_at
    reviews = list(source.reviews(7))
    assert reviews[0].state == "approved"
    runs = list(source.workflow_runs(7))
    assert runs[0].name == "CI" and runs[0].conclusion == "success"


def test_conformance_batch_and_csv(tmp_path):
    log = build_ocel(
        [
            _commit("a" * 40, "2026-01-01T00:00:00Z"),
            _commit("b" * 40, "2026-01-02T00:00:00Z"),
        ],
        WorkSpec(key="batch", title="Batch"),
    )
    model = load_builtin_model("normative_commit_only.json")
    results = conform_batch(log, model)
    assert len(results) == 1 and results[0].fitness == 1.0
    path = tmp_path / "conformance.csv"
    write_conformance_csv(results, path)
    rows = list(csv.DictReader(path.open(encoding="utf-8"), delimiter=";"))
    assert rows[0]["work_id"] and float(rows[0]["fitness"]) == 1.0


def test_dataset_and_sqlite_queries(tmp_path):
    log = build_ocel([_commit("c" * 40, "2026-01-01T00:00:00Z")], WorkSpec(key="d", title="D"))
    out = tmp_path / "dataset"
    manifest = write_dataset(log, out, dataset_id="ds1", source="test")
    assert read_manifest(out / "manifest.json")["id"] == "ds1"
    assert verify_dataset(out)["ok"] is True
    db = tmp_path / "log.sqlite"
    store = SqliteStore(db)
    store.write(log)
    store.register_dataset(manifest.to_dict())
    assert store.list_datasets()[0]["id"] == "ds1"
    store.record_interventions(
        [{"work_id": "d", "intervention": "i1", "utility": 0.5, "escalation": False, "reason": "test"}],
        run_id="run-test",
    )
    assert store.list_interventions()[0]["intervention"] == "i1"
    assert store.query_events(event_type="commit")
    assert store.query_objects(object_type="work")
    assert store.events_for_object(manifest.id or "missing") == []


def test_cli_bpmn_and_backup(tmp_path):
    bpmn = tmp_path / "process.bpmn"
    bpmn.write_text(
        """<?xml version="1.0"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">
  <bpmn:process id="p">
    <bpmn:startEvent id="start"/>
    <bpmn:task id="task" name="Commit"/>
    <bpmn:endEvent id="end"/>
    <bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="task"/>
    <bpmn:sequenceFlow id="f2" sourceRef="task" targetRef="end"/>
  </bpmn:process>
</bpmn:definitions>""",
        encoding="utf-8",
    )
    model_path = tmp_path / "model.json"
    assert main(["bpmn-import", "--bpmn", str(bpmn), "--out", str(model_path)]) == 0
    assert json.loads(model_path.read_text(encoding="utf-8"))["transitions"]
    assert import_bpmn(bpmn).transitions
    pnml = tmp_path / "process.pnml"
    write_pnml(import_bpmn(bpmn), pnml)
    assert import_pnml(pnml).transitions

    root = tmp_path / "project"
    (root / "documents").mkdir(parents=True)
    (root / "documents" / "a.md").write_text("# A\n", encoding="utf-8")
    archive = tmp_path / "backup.zip"
    assert main(["backup", "--root", str(root), "--out", str(archive)]) == 0
    assert archive.exists()
    assert main(["backup", "--verify", str(archive)]) == 0
