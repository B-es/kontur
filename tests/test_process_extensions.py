"""Tests for the S1-S8 process-layer extensions."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kontur.adapters.sqlite_store import SqliteStore
from kontur.domain.auth import AuthStore, sign_session, verify_session
from kontur.domain.bpmn import import_bpmn
from kontur.domain.normative import load_builtin_model
from kontur.domain.ocel import (
    Attribute,
    EventObjectLink,
    ObjectObjectLink,
    OcelEvent,
    OcelLog,
    OcelObject,
)
from kontur.domain.security import AliasVault, is_bot
from kontur.domain.work import WorkSpec
from kontur.pipeline.agents import INTERVENTIONS, run_agent_cycle
from kontur.pipeline.backup import create_backup, verify_backup
from kontur.pipeline.dataset import verify_dataset, write_dataset
from kontur.pipeline.platform import augment_with_platform
from kontur.pipeline.reports import (
    build_work_card,
    write_deviations_csv,
    write_work_cards_json,
    write_work_cards_markdown,
    write_work_cards_xlsx,
)
from kontur.pipeline.trajectory import trajectory_for_work
from kontur.ports.platform import (
    PlatformComment,
    PlatformIssue,
    PlatformPullRequest,
    PlatformReview,
    PlatformRun,
)


def _log() -> OcelLog:
    work = WorkSpec(key="w1", title="Test work")
    student = "student_1"
    artifact = "artifact_1"
    log = OcelLog(
        object_types={"work": (), "student": (), "artifact": ()},
        event_types={"commit": (), "review_submit": (), "review_approve": ()},
    )
    log.add_object(OcelObject(id=work.id, type="work", attributes=()))
    log.add_object(OcelObject(id=student, type="student", attributes=()))
    log.add_object(OcelObject(id=artifact, type="artifact", attributes=()))
    log.add_object_link(ObjectObjectLink(source_id=artifact, target_id=work.id, qualifier="belongs_to"))
    for index, (event_type, time) in enumerate(
        [
            ("commit", "2026-01-15T10:00:00Z"),
            ("review_submit", "2026-01-15T10:10:00Z"),
            ("commit", "2026-01-15T10:20:00Z"),
        ]
    ):
        log.add_event(
            OcelEvent(
                id=f"event_{index}",
                type=event_type,
                time=time,
                attributes=(Attribute(name="sha", value=f"{index:040d}"),),
                links=(
                    EventObjectLink(object_id=work.id, qualifier="relates_to_work"),
                    EventObjectLink(object_id=student, qualifier="author"),
                    EventObjectLink(object_id=artifact, qualifier="changes"),
                ),
            )
        )
    return log


def test_ocel_object_links_roundtrip(tmp_path: Path):
    log = _log()
    path = tmp_path / "ocel.json"
    log.write(path)
    assert OcelLog.read(path).object_links == log.object_links
    assert json.loads(path.read_text(encoding="utf-8"))["objectRelationships"]
    store = SqliteStore(tmp_path / "ocel.sqlite")
    store.write(log)
    assert store.read().object_links == log.object_links


def test_dataset_manifest_and_verification(tmp_path: Path):
    log = _log()
    manifest = write_dataset(log, tmp_path / "ds", dataset_id="ds1", source="test")
    assert manifest.event_count == 3
    result = verify_dataset(tmp_path / "ds")
    assert result["ok"] is True
    (tmp_path / "ds" / "ocel.json").write_text("{}\n", encoding="utf-8")
    assert verify_dataset(tmp_path / "ds")["ok"] is False


def test_security_and_alias_vault(tmp_path: Path):
    assert is_bot("dependabot[bot]")
    assert not is_bot("student")
    vault = AliasVault(tmp_path / "aliases.json")
    pseudonym = vault.put("student@example.com")
    assert vault.resolve(pseudonym) == "student@example.com"
    assert vault.digest("student@example.com")
    vault.forget(pseudonym)
    assert vault.resolve(pseudonym) is None


def test_auth_store_and_session(tmp_path: Path):
    store = AuthStore(tmp_path / "users.sqlite")
    user = store.add_user("mentor", "secret", role="mentor", display_name="Mentor")
    assert store.verify("mentor", "wrong") is None
    assert store.verify("mentor", "secret") == user
    token = sign_session(user)
    payload = verify_session(token)
    assert payload and payload["role"] == "mentor"
    assert store.set_role(user.id, "admin").role == "admin"
    store.delete_user(user.id)
    assert store.list_users() == ()


class FakePlatformSource:
    def __init__(self):
        self.closed = False

    def pull_requests(self, since=None):
        return [
            PlatformPullRequest(
                number=1,
                title="Add chapter",
                state="closed",
                author="student",
                created_at="2026-01-15T10:00:00Z",
                updated_at="2026-01-15T11:00:00Z",
                merged_at="2026-01-15T11:00:00Z",
                head_sha="a" * 40,
                base_ref="main",
                url="https://example.test/pr/1",
            )
        ]

    def reviews(self, pr_number):
        return [
            PlatformReview(
                id="r1",
                pr_number=pr_number,
                author="mentor",
                state="approved",
                submitted_at="2026-01-15T10:30:00Z",
            )
        ]

    def comments(self, pr_number):
        return [
            PlatformComment(
                id="c1",
                pr_number=pr_number,
                author="mentor",
                created_at="2026-01-15T10:20:00Z",
                body="ok",
            )
        ]

    def issues(self, since=None):
        return [
            PlatformIssue(
                number=2,
                title="Fix",
                state="closed",
                author="student",
                created_at="2026-01-15T09:00:00Z",
                updated_at="2026-01-15T09:30:00Z",
                closed_at="2026-01-15T09:30:00Z",
            )
        ]

    def workflow_runs(self, pr_number):
        return [
            PlatformRun(
                id="run1",
                pr_number=pr_number,
                name="CI",
                status="completed",
                conclusion="success",
                created_at="2026-01-15T10:40:00Z",
                head_sha="a" * 40,
            )
        ]


def test_platform_augmentation():
    log = _log()
    result = augment_with_platform(log, WorkSpec(key="w1", title="Test work"), FakePlatformSource(), salt="test")
    assert result.pull_requests == 1
    assert result.reviews == 1
    assert result.events_added >= 5
    types = {event.type for event in log.events.values()}
    assert {"pr_open", "pr_merge", "review_approve", "comment", "issue_open", "ci_run"} <= types


def test_trajectory_metrics():
    log = _log()
    metrics = trajectory_for_work(log, next(obj.id for obj in log.objects.values() if obj.type == "work"))
    assert metrics.act_count == 3
    assert metrics.intensity is not None
    assert metrics.role_entropy is not None
    assert metrics.bins == 1


def test_bpmn_import(tmp_path: Path):
    path = tmp_path / "model.bpmn"
    path.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">
  <bpmn:process id="p1">
    <bpmn:startEvent id="start"/>
    <bpmn:task id="task1" name="commit" data-event-type="commit"/>
    <bpmn:endEvent id="end"/>
    <bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="task1"/>
    <bpmn:sequenceFlow id="f2" sourceRef="task1" targetRef="end"/>
  </bpmn:process>
</bpmn:definitions>
""",
        encoding="utf-8",
    )
    model = import_bpmn(path, model_id="test")
    assert model.id == "test"
    assert [transition.label for transition in model.transitions if transition.label] == ["commit"]


def test_agents_and_reports(tmp_path: Path):
    log = _log()
    model = load_builtin_model()
    report = run_agent_cycle(log, model)
    assert report.decisions
    assert all(decision.intervention in INTERVENTIONS for decision in report.decisions)
    assert report.observations
    assert {item.agent for item in report.observations} >= {"analyst", "coordinator"}
    cards = [build_work_card(decision.work_id, None, None, decision) for decision in report.decisions]
    write_work_cards_json(cards, tmp_path / "cards.json")
    write_work_cards_markdown(cards, tmp_path / "cards.md")
    write_work_cards_xlsx(cards, tmp_path / "cards.xlsx")
    write_deviations_csv((), tmp_path / "deviations.csv")
    assert (tmp_path / "cards.xlsx").exists()


def test_backup_and_verify(tmp_path: Path):
    root = tmp_path / "project"
    (root / "documents").mkdir(parents=True)
    (root / "documents" / "a.md").write_text("# A\n", encoding="utf-8")
    (root / ".kontur").mkdir()
    (root / ".kontur" / "content.sqlite").write_bytes(b"x")
    result = create_backup(root, tmp_path / "backup.zip")
    assert result["files"] == 2
    assert verify_backup(tmp_path / "backup.zip")["ok"] is True
