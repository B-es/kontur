from __future__ import annotations

import json
from pathlib import Path

import pytest

from kontur.cli import main
from kontur.domain.normative import NormativeModelError, load_builtin_model
from kontur.domain.ocel import Attribute, EventObjectLink, OcelEvent, OcelLog, OcelObject
from kontur.domain.work import WorkSpec
from kontur.pipeline.conformance import conform_log, conform_work


def _build_log(
    *,
    include_review: bool = True,
    verdict: str = "approved",
    order: tuple[str, ...] = ("commit", "review", "merge"),
    extra_commit: bool = False,
) -> tuple[OcelLog, str]:
    work = WorkSpec(key="w1", title="Test work")
    log = OcelLog(object_types={}, event_types={})
    log.add_object(OcelObject(id=work.id, type="work"))
    student = OcelObject(id="student-1", type="student")
    review = OcelObject(
        id="review-1",
        type="review",
        attributes=(Attribute(name="verdict", value=verdict),),
    )
    log.add_object(student)
    log.add_object(review)

    types = {
        "commit": "commit",
        "review": "review_submit",
        "merge": "pr_merge",
    }

    def add(kind: str, index: int) -> None:
        links = [EventObjectLink(object_id=work.id, qualifier="relates_to_work")]
        if kind == "commit":
            links.append(EventObjectLink(object_id=student.id, qualifier="author"))
        elif kind == "review":
            links.append(EventObjectLink(object_id=review.id, qualifier="review"))
        log.add_event(
            OcelEvent(
                id=f"e{index}-{kind}",
                type=types[kind],
                time=f"2026-01-15T{9 + index:02d}:00:00Z",
                links=tuple(links),
            )
        )

    for index, kind in enumerate(order, start=1):
        if kind == "review" and not include_review:
            continue
        add(kind, index)
    if extra_commit:
        add("commit", len(order) + 1)
    return log, work.id


def test_missing_review_is_one_model_move() -> None:
    log, work_id = _build_log(order=("commit", "merge"), include_review=False)
    result = conform_work(log, work_id, load_builtin_model())
    assert 0.0 < result.fitness < 1.0
    assert result.cost == pytest.approx(1.0)
    assert result.c0 == pytest.approx(4.6)
    assert any(
        step.kind == "model" and step.transition_id == "t_review"
        for step in result.deviations
    )


def test_out_of_order_review_is_a_log_move() -> None:
    log, work_id = _build_log(order=("review", "commit", "merge"))
    result = conform_work(log, work_id, load_builtin_model())
    assert result.fitness < 1.0
    assert any(
        step.kind == "log" and step.event_type == "review_submit"
        for step in result.deviations
    )


def test_rejected_review_is_not_a_sync_move() -> None:
    log, work_id = _build_log(verdict="changes_requested")
    result = conform_work(log, work_id, load_builtin_model())
    assert result.fitness < 1.0
    assert any(
        step.kind == "log" and step.event_type == "review_submit"
        for step in result.deviations
    )


def test_extra_commit_after_merge_is_a_log_move() -> None:
    log, work_id = _build_log(extra_commit=True)
    result = conform_work(log, work_id, load_builtin_model())
    assert result.fitness == pytest.approx(1.0 - 0.8 / 6.2)
    assert any(
        step.kind == "log" and step.event_type == "commit"
        for step in result.deviations
    )


def test_conform_log_returns_one_result() -> None:
    log, _ = _build_log()
    results = conform_log(log, load_builtin_model())
    assert len(results) == 1
    assert results[0].fitness == pytest.approx(1.0)


def test_conform_cli_writes_report(tmp_path: Path, capsys) -> None:
    log, _ = _build_log()
    ocel_path = tmp_path / "ocel.json"
    out_path = tmp_path / "conformance.json"
    log.write(ocel_path)

    assert (
        main(
            [
                "conform",
                "--ocel",
                str(ocel_path),
                "--out",
                str(out_path),
            ]
        )
        == 0
    )
    output = capsys.readouterr().out
    assert "fitness:         1.0000" in output
    payload = json.loads(out_path.read_text(encoding="utf-8"))
    assert payload["model"] == "normative-development-v1"
    assert payload["results"][0]["fitness"] == pytest.approx(1.0)
    assert payload["results"][0]["deviations"] == []


def test_commit_only_baseline_accepts_git_logs() -> None:
    log, work_id = _build_log(
        order=("commit", "review", "merge"),
        include_review=False,
    )
    # Keep only commits for the commit-only baseline.
    only_commits = OcelLog(
        object_types=log.object_types,
        event_types=log.event_types,
        objects=dict(log.objects),
        events={
            event_id: event
            for event_id, event in log.events.items()
            if event.type == "commit"
        },
    )
    result = conform_work(
        only_commits,
        work_id,
        load_builtin_model("normative_commit_only.json"),
    )
    assert result.fitness == pytest.approx(1.0)
    assert result.cost == pytest.approx(0.0)


def test_unknown_work_is_reported() -> None:
    log, _ = _build_log()
    with pytest.raises(NormativeModelError):
        conform_work(log, "missing-work", load_builtin_model())
