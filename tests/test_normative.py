from __future__ import annotations

import pytest

from kontur.domain.normative import (
    Condition,
    Effect,
    NormativeModel,
    Transition,
    Variable,
    ViolationWeights,
    apply_effects,
    effective_attribute,
    load_builtin_model,
    normalize_marking,
    project_work,
)
from kontur.domain.ocel import Attribute, EventObjectLink, OcelEvent, OcelLog, OcelObject
from kontur.domain.work import WorkSpec


def _model() -> NormativeModel:
    return load_builtin_model()


def _log(verdict: str = "approved") -> tuple[OcelLog, str]:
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

    def event(event_id: str, event_type: str, time: str, links: tuple[EventObjectLink, ...]) -> None:
        log.add_event(OcelEvent(id=event_id, type=event_type, time=time, links=links))

    event(
        "e1",
        "commit",
        "2026-01-15T10:00:00Z",
        (
            EventObjectLink(object_id=work.id, qualifier="relates_to_work"),
            EventObjectLink(object_id=student.id, qualifier="author"),
        ),
    )
    event(
        "e2",
        "review_submit",
        "2026-01-15T11:00:00Z",
        (
            EventObjectLink(object_id=work.id, qualifier="relates_to_work"),
            EventObjectLink(object_id=review.id, qualifier="review"),
        ),
    )
    event(
        "e3",
        "pr_merge",
        "2026-01-15T12:00:00Z",
        (EventObjectLink(object_id=work.id, qualifier="relates_to_work"),),
    )
    return log, work.id


def test_builtin_model_structure() -> None:
    model = _model()
    assert model.id == "normative-development-v1"
    assert model.places == ("p_start", "p_dev", "p_review", "p_done")
    assert len(model.transitions) == 4
    assert model.weights.order == pytest.approx(0.8)
    assert model.weights.missing == pytest.approx(1.0)
    assert model.transition("t_review").guard


def test_model_json_roundtrip() -> None:
    model = _model()
    restored = NormativeModel.from_json(
        __import__("json").dumps(model.to_dict(), ensure_ascii=False)
    )
    assert restored.id == model.id
    assert restored.places == model.places
    assert restored.initial_marking == model.initial_marking
    assert restored.final_marking == model.final_marking
    assert restored.weights == model.weights
    assert restored.transitions == model.transitions


def test_marking_and_transition_fire() -> None:
    model = _model()
    start = model.initial_marking
    commit = model.transition("t_start_commit")
    assert commit.enabled(start)
    assert commit.fire(start) == (("p_dev", 1),)
    assert not commit.enabled(commit.fire(start))

    more = model.transition("t_more_commit")
    assert more.enabled(commit.fire(start))
    assert more.fire(commit.fire(start)) == (("p_dev", 1),)
    assert normalize_marking({"p_a": 0, "p_b": 2}) == (("p_b", 2),)


def test_weight_formulas() -> None:
    weights = ViolationWeights()
    assert weights.log_move("order") == pytest.approx(0.8)
    assert weights.log_move("order", main_branch=True) == pytest.approx(1.0)
    assert weights.log_move("order", fixed_later=True) == pytest.approx(0.64)
    assert weights.log_move("order", main_branch=True, fixed_later=True) == pytest.approx(0.8)
    assert weights.model_move("missing") == pytest.approx(1.0)
    assert weights.model_move("iteration", mandatory=False) == pytest.approx(0.2)


def test_guard_and_effects_use_overlay() -> None:
    review = OcelObject(
        id="review-1",
        type="review",
        attributes=(Attribute(name="verdict", value="approved"),),
    )
    condition = Condition(var="v_review", attribute="verdict", op="eq", value="approved")
    assert condition.evaluate({"v_review": review}, None, ()) is True  # type: ignore[arg-type]

    transition = Transition(
        id="t",
        label="review_submit",
        consumes=(("p", 1),),
        produces=(("q", 1),),
        variables=(Variable(name="v_review", object_type="review"),),
        effects=(Effect(var="v_review", attribute="verdict", value="approved"),),
    )
    overlay = apply_effects(transition, {"v_review": review}, ())
    assert effective_attribute(review, "verdict", overlay) == "approved"
    assert effective_attribute(review, "verdict", ()) == "approved"


def test_projection_orders_by_time() -> None:
    log, work_id = _log()
    ordered = project_work(log, work_id)
    assert [event.id for event in ordered] == ["e1", "e2", "e3"]


def test_conformant_alignment_is_free() -> None:
    from kontur.pipeline.conformance import conform_work

    log, work_id = _log()
    result = conform_work(log, work_id, _model())
    assert result.fitness == pytest.approx(1.0)
    assert result.cost == pytest.approx(0.0)
    assert result.c0 == pytest.approx(5.4)
    assert [step.kind for step in result.steps] == ["sync", "sync", "sync"]
    assert result.deviations == ()
