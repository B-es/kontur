"""Weighted conformance checking for the normative OCPN.

The implementation follows chapter 2: an alignment is a sequence of sync, log,
and model moves; sync moves are free, log/model moves are weighted; fitness is
``1 - C / C0``.  The search is A* with an admissible zero heuristic (therefore
it is exact) and a small state space suitable for one work at a time.
"""

from __future__ import annotations

import csv
import heapq
from dataclasses import dataclass
from itertools import product
from pathlib import Path
from typing import Iterable, Mapping

from ..domain.normative import (
    Marking,
    NormativeModel,
    NormativeModelError,
    Overlay,
    Transition,
    Variable,
    apply_effects,
    project_work,
    resolve_work_id,
)
from ..domain.ocel import OcelEvent, OcelLog, OcelObject

_EVENT_CLASS = {
    "checkpoint_missed": "deadline",
    "review_request_changes": "iteration",
}

DEFAULT_MAX_STATES = 200_000


class ConformanceLimitError(RuntimeError):
    """Raised when an alignment exceeds its state limit."""


@dataclass(frozen=True, slots=True)
class AlignmentStep:
    kind: str
    cost: float
    event_id: str | None = None
    transition_id: str | None = None
    event_type: str | None = None
    transition_label: str | None = None
    violation_class: str | None = None
    object_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.kind not in {"sync", "log", "model"}:
            raise ValueError(f"unknown alignment step kind: {self.kind!r}")

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "cost": self.cost,
            "event_id": self.event_id,
            "transition_id": self.transition_id,
            "event_type": self.event_type,
            "transition_label": self.transition_label,
            "violation_class": self.violation_class,
            "object_ids": list(self.object_ids),
        }


@dataclass(frozen=True, slots=True)
class ConformanceResult:
    work_id: str
    model_id: str
    fitness: float
    cost: float
    c0: float
    trace_length: int
    steps: tuple[AlignmentStep, ...]
    deviations: tuple[AlignmentStep, ...]
    error: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "work_id": self.work_id,
            "model_id": self.model_id,
            "fitness": self.fitness,
            "cost": self.cost,
            "c0": self.c0,
            "trace_length": self.trace_length,
            "deviations": [step.to_dict() for step in self.deviations],
            "alignment": [step.to_dict() for step in self.steps],
            "error": self.error,
        }


def conform_work(
    log: OcelLog,
    work_id: str,
    model: NormativeModel,
    *,
    max_states: int = DEFAULT_MAX_STATES,
    max_cost: float | None = None,
) -> ConformanceResult:
    """Align one work projection against ``model``."""
    trace = project_work(log, work_id)
    c0 = _c0(trace, model)
    cost, steps = _search(log, trace, model, max_states=max_states, max_cost=max_cost)
    if c0 <= 0.0:
        fitness = 1.0 if cost <= 0.0 else 0.0
    else:
        fitness = max(0.0, min(1.0, 1.0 - cost / c0))
    deviations = tuple(step for step in steps if step.kind != "sync")
    return ConformanceResult(
        work_id=work_id,
        model_id=model.id,
        fitness=fitness,
        cost=cost,
        c0=c0,
        trace_length=len(trace),
        steps=steps,
        deviations=deviations,
    )


def conform_log(
    log: OcelLog,
    model: NormativeModel,
    work_ids: Iterable[str] | None = None,
    *,
    max_states: int = DEFAULT_MAX_STATES,
    max_cost: float | None = None,
) -> tuple[ConformanceResult, ...]:
    """Align every work in the log, or the explicitly supplied work ids."""
    if work_ids is None:
        ids = sorted(
            obj.id for obj in log.objects.values() if obj.type == "work"
        )
    else:
        ids = [resolve_work_id(log, value) for value in work_ids]
    if not ids:
        raise NormativeModelError("log contains no work objects")
    return tuple(conform_work(log, work_id, model, max_states=max_states, max_cost=max_cost) for work_id in ids)


def _c0(trace: tuple[OcelEvent, ...], model: NormativeModel) -> float:
    log_cost = sum(_log_move_cost(event, model) for event in trace)
    return log_cost + _min_model_cost(model)


def _min_model_cost(model: NormativeModel) -> float:
    if model.initial_marking == model.final_marking:
        return 0.0
    distances: dict[Marking, float] = {model.initial_marking: 0.0}
    heap: list[tuple[float, int, Marking]] = [(0.0, 0, model.initial_marking)]
    counter = 0
    closed: set[Marking] = set()
    while heap:
        cost, _, marking = heapq.heappop(heap)
        if marking in closed:
            continue
        closed.add(marking)
        if marking == model.final_marking:
            return cost
        for transition in model.transitions:
            if not transition.enabled(marking):
                continue
            new_marking = transition.fire(marking)
            new_cost = cost + _model_move_cost(transition, model)
            if new_cost < distances.get(new_marking, float("inf")):
                distances[new_marking] = new_cost
                counter += 1
                heapq.heappush(heap, (new_cost, counter, new_marking))
    raise NormativeModelError("final marking is not reachable in the model")


def _search(
    log: OcelLog,
    trace: tuple[OcelEvent, ...],
    model: NormativeModel,
    *,
    max_states: int = DEFAULT_MAX_STATES,
    max_cost: float | None = None,
) -> tuple[float, tuple[AlignmentStep, ...]]:
    State = tuple[int, Marking, Overlay]
    start: State = (0, model.initial_marking, ())
    goal_index = len(trace)
    goal_marking = model.final_marking

    best: dict[State, float] = {start: 0.0}
    parent: dict[State, tuple[State, AlignmentStep]] = {}
    heap: list[tuple[float, int, State]] = [(0.0, 0, start)]
    counter = 0
    closed: set[State] = set()

    while heap:
        cost, _, state = heapq.heappop(heap)
        if state in closed:
            continue
        if cost > best.get(state, float("inf")):
            continue
        closed.add(state)
        if len(closed) > max_states:
            raise ConformanceLimitError(
                f"alignment exceeded {max_states} states; reduce the session or raise the limit"
            )
        if max_cost is not None and cost > max_cost:
            raise ConformanceLimitError(
                f"alignment exceeded cost limit {max_cost}; best path costs {cost:.3f}"
            )
        index, marking, overlay = state

        if index == goal_index and marking == goal_marking:
            return cost, _reconstruct(parent, state)

        if index < goal_index:
            event = trace[index]
            for transition in model.transitions_by_label(event.type):
                if not transition.enabled(marking):
                    continue
                for binding in _bindings(transition, event, log, overlay):
                    new_marking = transition.fire(marking)
                    new_overlay = apply_effects(transition, binding, overlay)
                    new_state: State = (index + 1, new_marking, new_overlay)
                    step = AlignmentStep(
                        kind="sync",
                        cost=0.0,
                        event_id=event.id,
                        transition_id=transition.id,
                        event_type=event.type,
                        transition_label=transition.label,
                        object_ids=tuple(sorted({obj.id for obj in binding.values()})),
                    )
                    counter = _relax(
                        best, parent, heap, counter, state, new_state, cost, step
                    )

            violation_class = _log_class(event)
            step = AlignmentStep(
                kind="log",
                cost=model.weights.log_move(violation_class),
                event_id=event.id,
                event_type=event.type,
                violation_class=violation_class,
                object_ids=tuple(sorted({link.object_id for link in event.links})),
            )
            new_state = (index + 1, marking, overlay)
            counter = _relax(
                best,
                parent,
                heap,
                counter,
                state,
                new_state,
                cost + step.cost,
                step,
            )

        for transition in model.transitions:
            if not transition.enabled(marking):
                continue
            new_marking = transition.fire(marking)
            step = AlignmentStep(
                kind="model",
                cost=_model_move_cost(transition, model),
                transition_id=transition.id,
                transition_label=transition.label,
                violation_class=transition.violation_class,
            )
            new_state = (index, new_marking, overlay)
            counter = _relax(
                best,
                parent,
                heap,
                counter,
                state,
                new_state,
                cost + step.cost,
                step,
            )

    raise NormativeModelError("no alignment found")


def _relax(
    best: dict[tuple[int, Marking, Overlay], float],
    parent: dict[
        tuple[int, Marking, Overlay],
        tuple[tuple[int, Marking, Overlay], AlignmentStep],
    ],
    heap: list[tuple[float, int, tuple[int, Marking, Overlay]]],
    counter: int,
    current: tuple[int, Marking, Overlay],
    new_state: tuple[int, Marking, Overlay],
    new_cost: float,
    step: AlignmentStep,
) -> int:
    if new_state == current and step.cost == 0.0:
        return counter
    if new_cost >= best.get(new_state, float("inf")):
        return counter
    best[new_state] = new_cost
    parent[new_state] = (current, step)
    counter += 1
    heapq.heappush(heap, (new_cost, counter, new_state))
    return counter


def _reconstruct(
    parent: dict[
        tuple[int, Marking, Overlay],
        tuple[tuple[int, Marking, Overlay], AlignmentStep],
    ],
    goal: tuple[int, Marking, Overlay],
) -> tuple[AlignmentStep, ...]:
    steps: list[AlignmentStep] = []
    state = goal
    while state in parent:
        previous, step = parent[state]
        steps.append(step)
        state = previous
    steps.reverse()
    return tuple(steps)


def _bindings(
    transition: Transition,
    event: OcelEvent,
    log: OcelLog,
    overlay: Overlay,
) -> Iterable[Mapping[str, OcelObject]]:
    variables = transition.variables
    if not variables:
        if all(condition.evaluate({}, event, overlay) for condition in transition.guard):
            yield {}
        return

    candidate_lists: list[list[OcelObject]] = []
    for variable in variables:
        candidates = _candidate_objects(event, variable, log)
        if not candidates:
            return
        candidate_lists.append(candidates)

    for combination in product(*candidate_lists):
        if len({obj.id for obj in combination}) != len(combination):
            continue
        binding = {
            variable.name: obj for variable, obj in zip(variables, combination)
        }
        if all(
            condition.evaluate(binding, event, overlay)
            for condition in transition.guard
        ):
            yield binding


def _candidate_objects(
    event: OcelEvent,
    variable: Variable,
    log: OcelLog,
) -> list[OcelObject]:
    qualifier = variable.qualifier
    object_type = variable.object_type
    seen: set[str] = set()
    result: list[OcelObject] = []
    for link in event.links:
        if qualifier is not None and link.qualifier != qualifier:
            continue
        obj = log.objects.get(link.object_id)
        if obj is None or obj.type != object_type or obj.id in seen:
            continue
        seen.add(obj.id)
        result.append(obj)
    result.sort(key=lambda obj: obj.id)
    return result


def _log_class(event: OcelEvent) -> str:
    return _EVENT_CLASS.get(event.type, "order")


def _log_move_cost(event: OcelEvent, model: NormativeModel) -> float:
    return model.weights.log_move(_log_class(event))


def _model_move_cost(transition: Transition, model: NormativeModel) -> float:
    if transition.label is None:
        return 0.0
    return model.weights.model_move(
        transition.violation_class, mandatory=transition.mandatory
    )


def conform_batch(
    log: OcelLog,
    model: NormativeModel,
    work_ids: Iterable[str] | None = None,
    *,
    max_states: int = DEFAULT_MAX_STATES,
    max_cost: float | None = None,
) -> tuple[ConformanceResult, ...]:
    """Batch alignment with per-work failure isolation (NFR-3)."""
    if work_ids is None:
        ids = sorted(obj.id for obj in log.objects.values() if obj.type == "work")
    else:
        ids = [resolve_work_id(log, value) for value in work_ids]
    if not ids:
        raise NormativeModelError("log contains no work objects")
    results: list[ConformanceResult] = []
    for work_id in ids:
        try:
            results.append(conform_work(log, work_id, model, max_states=max_states, max_cost=max_cost))
        except Exception as exc:  # noqa: BLE001 - one bad work must not abort the batch
            results.append(
                ConformanceResult(
                    work_id=work_id,
                    model_id=model.id,
                    fitness=0.0,
                    cost=0.0,
                    c0=0.0,
                    trace_length=0,
                    steps=(),
                    deviations=(),
                    error=f"{type(exc).__name__}: {exc}",
                )
            )
    return tuple(results)


def write_conformance_csv(results: Iterable[ConformanceResult], path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter=";")
        writer.writerow(["work_id", "model_id", "fitness", "cost", "c0", "trace_length", "deviations"])
        for result in results:
            writer.writerow(
                [
                    result.work_id,
                    result.model_id,
                    f"{result.fitness:.6f}",
                    f"{result.cost:.6f}",
                    f"{result.c0:.6f}",
                    result.trace_length,
                    len(result.deviations),
                ]
            )
