"""Tests for the audit-gap closures: object ids, trajectory series, reports, agents."""

from __future__ import annotations

from kontur.adapters.sqlite_store import SqliteStore
from kontur.domain.normative import load_builtin_model
from kontur.pipeline.agents import (
    coordinator_decision,
    render_message,
)
from kontur.pipeline.conformance import ConformanceResult, conform_work
from kontur.pipeline.normalize import build_ocel
from kontur.pipeline.reports import (
    build_stream_summary,
    build_work_card,
    write_experiment_protocol,
    write_stream_summary,
)
from kontur.pipeline.trajectory import (
    dilation_test,
    trajectory_for_participant,
    trajectory_for_work,
    trajectory_participants,
    trajectory_stream,
)
from kontur.domain.work import WorkSpec
from kontur.ports.git_source import RawFileChange

from .helpers import sample_commit, valid_log


def _multi_commit_log():
    work = WorkSpec(key="w-series", title="Series")
    files = (RawFileChange(path="chapter.md", old_path=None, change_type="modified"),)
    commits = [
        sample_commit(sha=f"{i:040x}", files=files, committer_date=f"2026-01-0{i}T10:00:00+00:00")
        for i in range(1, 5)
    ]
    return build_ocel(commits, work, salt="test")


def test_alignment_steps_include_object_ids():
    log = valid_log()
    work_id = next(obj.id for obj in log.objects.values() if obj.type == "work")
    result = conform_work(log, work_id, load_builtin_model("normative_commit_only.json"))
    sync = [step for step in result.steps if step.kind == "sync"]
    assert sync and all(step.object_ids for step in sync)
    assert "object_ids" in sync[0].to_dict()


def test_trajectory_daily_participant_stream_and_dilation():
    log = _multi_commit_log()
    work_id = next(obj.id for obj in log.objects.values() if obj.type == "work")
    student_id = next(obj.id for obj in log.objects.values() if obj.type == "student")
    work = trajectory_for_work(log, work_id)
    assert work.act_count >= 3
    assert work.daily and sum(count for _, count in work.daily) >= 3
    participant = trajectory_for_participant(log, student_id)
    assert participant.work_id == student_id
    assert trajectory_participants(log)
    stream = trajectory_stream(log)
    assert stream.work_id == "stream"
    before = dilation_test(log, work_id, pieces=2)
    assert {"before", "after", "delta"} <= set(before)


def test_stream_summary_and_protocol(tmp_path):
    log = valid_log()
    work_id = next(obj.id for obj in log.objects.values() if obj.type == "work")
    result = conform_work(log, work_id, load_builtin_model("normative_commit_only.json"))
    metrics = trajectory_for_work(log, work_id)
    card = build_work_card(work_id, result, metrics)
    summary = build_stream_summary([card], [result])
    assert summary.work_count == 1
    assert 0.0 <= summary.risk_share <= 1.0
    write_stream_summary(summary, tmp_path / "stream.json")
    write_experiment_protocol(
        tmp_path / "protocol.json",
        model_id=result.model_id,
        dataset_version="test",
        parameters={"seed": 1},
        cards=[card],
    )
    assert (tmp_path / "stream.json").exists()
    assert (tmp_path / "protocol.json").exists()


def test_repeated_rejection_and_forbidden_template():
    result = ConformanceResult(
        work_id="w1",
        model_id="m",
        fitness=0.9,
        cost=0.1,
        c0=1.0,
        trace_length=1,
        steps=(),
        deviations=(),
    )
    decision = coordinator_decision(result, None, repeated_rejections=2)
    assert decision.intervention == "i4"
    assert decision.escalation is True
    assert "repeated" in decision.rule
    message = render_message(
        decision.__class__(
            work_id="w1",
            intervention="i4",
            utility=1.0,
            u_conf=1.0,
            u_traj=1.0,
            u_load=0.0,
            escalation=True,
            reason="провал",
        )
    )
    assert "провал" not in message


def test_intervention_reaction_persistence(tmp_path):
    store = SqliteStore(tmp_path / "audit.sqlite")
    store.record_interventions(
        [
            {
                "work_id": "w1",
                "intervention": "i2",
                "utility": 0.7,
                "escalation": False,
                "reason": "test",
                "rule": "max utility",
                "data": ["fitness=0.5"],
            }
        ],
        run_id="run-1",
    )
    rows = store.list_interventions()
    assert rows and rows[0]["rule"] == "max utility"
    assert store.record_reaction(rows[0]["id"], "opened") is True
    assert store.list_interventions()[0]["reaction"] == "opened"
    assert store.weekly_counts("2000-01-01T00:00:00Z")["w1"] == 1
