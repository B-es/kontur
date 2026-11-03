"""Regression tests for the final ТЗ-closure items (FR/NFR)."""

from __future__ import annotations

from pathlib import Path

import pytest

from kontur.adapters.pydriller_source import PyDrillerGitSource, available as pydriller_available
from kontur.adapters.sqlite_store import SqliteStore
from kontur.content.model import ProjectConfig
from kontur.content.service import ContentProject
from kontur.domain.normative import load_builtin_model
from kontur.domain.ocel import Attribute, OcelEvent, OcelLog
from kontur.domain.security import AliasVault
from kontur.pipeline.agents import AgentRuntime, participant_ids_for_work
from kontur.pipeline.conformance import ConformanceLimitError, conform_work
from kontur.pipeline.dataset import write_dataset
from kontur.pipeline.dataset import verify_dataset
from kontur.pipeline.dedup import dedupe_events
from kontur.pipeline.normalize import build_ocel
from kontur.domain.work import WorkSpec

from .helpers import sample_commit, valid_log


def _work_id(log: OcelLog) -> str:
    return next(obj.id for obj in log.objects.values() if obj.type == "work")


def test_dedup_key_separates_sources() -> None:
    def event(event_id: str, source: str) -> OcelEvent:
        return OcelEvent(
            id=event_id,
            type="commit",
            time="2026-01-01T00:00:00Z",
            attributes=(Attribute(name="source", value=source),),
            links=(),
        )

    log = OcelLog(object_types={}, event_types={}, objects={}, events={})
    log.add_event(event("e1", "git"))
    log.add_event(event("e2", "platform"))
    result = dedupe_events(log)
    assert len(result.log.events) == 2
    assert not result.removed


def test_max_cost_raises() -> None:
    log = valid_log()
    with pytest.raises(ConformanceLimitError):
        conform_work(log, _work_id(log), load_builtin_model(), max_cost=0.01)


def test_dataset_manifest_has_date_range(tmp_path: Path) -> None:
    log = valid_log()
    out = tmp_path / "dataset"
    write_dataset(log, out, dataset_id="d1")
    manifest = __import__("json").loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["date_min"] <= manifest["date_max"]
    assert verify_dataset(out)["ok"] is True


def test_alias_vault_access_log_and_config_journal(tmp_path: Path) -> None:
    vault = AliasVault(tmp_path / "aliases.json")
    pseudonym = vault.put("student@example.org")
    assert vault.resolve(pseudonym) == "student@example.org"
    log_text = vault.access_log_path.read_text(encoding="utf-8")
    assert "put" in log_text and "resolve" in log_text
    assert "student@example.org" not in log_text

    project = ContentProject(tmp_path / "project")
    project.save_config(ProjectConfig(content_dir="documents", mentor_name="mentor"))
    journal = tmp_path / "project" / ".kontur" / "config_journal.jsonl"
    assert journal.exists()
    assert "mentor" in journal.read_text(encoding="utf-8")


def test_participant_weekly_count_aggregates() -> None:
    log = valid_log()
    work = _work_id(log)
    participant = next(obj.id for obj in log.objects.values() if obj.type == "student")
    assert participant in participant_ids_for_work(log, work)
    runtime = AgentRuntime(
        log,
        load_builtin_model(),
        participant_weekly_counts={participant: 3},
    )
    assert runtime._weekly_count(work) == 3


def test_pydriller_adapter_is_optional() -> None:
    if not pydriller_available():
        with pytest.raises(Exception):
            PyDrillerGitSource(Path("."))
