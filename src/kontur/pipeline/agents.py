"""Seven-agent coordination layer (S6, chapter 2 section 2.5).

The process agents are deliberately rule-based: the coordinator enumerates
five interventions and selects the highest-utility one subject to a weekly
load limit.  The content layer has its own five agents; this module is the
process-side loop.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from ..domain.normative import NormativeModel
from ..domain.ocel import OcelLog
from .conformance import ConformanceResult, conform_log
from .trajectory import TrajectoryMetrics, trajectory_for_work

INTERVENTIONS = {
    "i0": "не вмешиваться",
    "i1": "напомнить о контрольной точке",
    "i2": "методическая подсказка",
    "i3": "назначить ревью",
    "i4": "эскалация руководителю",
}
W_CONF = 0.5
W_TRAJ = 0.3
W_LOAD = 0.2
THETA_MIN = 0.1
WEEKLY_LIMIT = 5


@dataclass(frozen=True, slots=True)
class AgentDecision:
    work_id: str
    intervention: str
    utility: float
    u_conf: float
    u_traj: float
    u_load: float
    escalation: bool
    reason: str
    role: str = "coordinator"
    rule: str = ""
    data: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "work_id": self.work_id,
            "intervention": self.intervention,
            "utility": self.utility,
            "u_conf": self.u_conf,
            "u_traj": self.u_traj,
            "u_load": self.u_load,
            "escalation": self.escalation,
            "reason": self.reason,
            "role": self.role,
            "rule": self.rule,
            "data": list(self.data),
        }


@dataclass(frozen=True, slots=True)
class AgentObservation:
    agent: str
    role: str
    kind: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {
            "agent": self.agent,
            "role": self.role,
            "kind": self.kind,
            "message": self.message,
        }


@dataclass(frozen=True, slots=True)
class AgentReport:
    run_id: str
    decisions: tuple[AgentDecision, ...]
    messages: tuple[str, ...]
    observations: tuple[AgentObservation, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "run_id": self.run_id,
            "decisions": [decision.to_dict() for decision in self.decisions],
            "messages": list(self.messages),
            "observations": [item.to_dict() for item in self.observations],
        }


class Agent:
    name = "agent"
    role = "assistant"
    kind = "reactive"

    def run(
        self,
        log: OcelLog,
        results: tuple[ConformanceResult, ...],
        trajectories: dict[str, TrajectoryMetrics],
        decisions: tuple[AgentDecision, ...],
    ) -> tuple[AgentObservation, ...]:
        raise NotImplementedError


class FixerAgent(Agent):
    name = "fixer"
    role = "fixer"
    kind = "reactive"

    def run(self, log, results, trajectories, decisions):
        notes: list[AgentObservation] = []
        if not log.events:
            notes.append(AgentObservation(self.name, self.role, self.kind, "В логе нет событий"))
        unlinked = sum(1 for event in log.events.values() if not event.links)
        if unlinked:
            notes.append(
                AgentObservation(
                    self.name,
                    self.role,
                    self.kind,
                    f"Событий без объектных связей: {unlinked}",
                )
            )
        return tuple(notes)


class NormalizerAgent(Agent):
    name = "normalizer"
    role = "normalizer"
    kind = "reactive"

    def run(self, log, results, trajectories, decisions):
        bad = [event.id for event in log.events.values() if not event.time or not event.time.endswith("Z")]
        if not bad:
            return ()
        return (
            AgentObservation(
                self.name,
                self.role,
                self.kind,
                f"Событий с некорректным/локальным временем: {len(bad)}",
            ),
        )


class AnalystAgent(Agent):
    name = "analyst"
    role = "analyst"
    kind = "cognitive"

    def run(self, log, results, trajectories, decisions):
        if not results:
            return ()
        mean = sum(result.fitness for result in results) / len(results)
        deviations = sum(len(result.deviations) for result in results)
        return (
            AgentObservation(
                self.name,
                self.role,
                self.kind,
                f"Работ: {len(results)}, среднее соответствие: {mean:.3f}, отклонений: {deviations}",
            ),
        )


class TrajectoryAgent(Agent):
    name = "trajectory"
    role = "trajectory"
    kind = "cognitive"

    def run(self, log, results, trajectories, decisions):
        if not trajectories:
            return ()
        low = [work for work, item in trajectories.items() if item.act_count >= 3 and (item.regularity or 0) < 0.5]
        if not low:
            return ()
        return (
            AgentObservation(
                self.name,
                self.role,
                self.kind,
                f"Низкая регулярность траектории: {', '.join(sorted(low))}",
            ),
        )


class AdviserAgent(Agent):
    name = "adviser"
    role = "adviser"
    kind = "cognitive"

    def run(self, log, results, trajectories, decisions):
        actionable = [decision for decision in decisions if decision.intervention != "i0"]
        return tuple(
            AgentObservation(
                self.name,
                self.role,
                self.kind,
                f"{decision.work_id}: {INTERVENTIONS[decision.intervention]}",
            )
            for decision in actionable
        )


class CoordinatorAgent(Agent):
    name = "coordinator"
    role = "coordinator"
    kind = "cognitive"

    def run(self, log, results, trajectories, decisions):
        if not decisions:
            return ()
        escalations = sum(1 for decision in decisions if decision.escalation)
        return (
            AgentObservation(
                self.name,
                self.role,
                self.kind,
                f"Решений: {len(decisions)}, эскалаций: {escalations}",
            ),
        )


class NotifierAgent(Agent):
    name = "notifier"
    role = "notifier"
    kind = "reactive"

    def run(self, log, results, trajectories, decisions):
        return tuple(
            AgentObservation(
                self.name,
                self.role,
                self.kind,
                f"Черновик уведомления для {decision.work_id}: {INTERVENTIONS[decision.intervention]}",
            )
            for decision in decisions
            if decision.escalation
        )


def participant_ids_for_work(log: OcelLog, work_id: str) -> tuple[str, ...]:
    """Return students/teams linked to the work through its events."""
    found: set[str] = set()
    for event in log.events.values():
        if not any(link.object_id == work_id for link in event.links):
            continue
        for link in event.links:
            obj = log.objects.get(link.object_id)
            if obj is not None and obj.type in {"student", "team"}:
                found.add(obj.id)
    return tuple(sorted(found))


class AgentRuntime:
    """Runs the seven process agents for every work."""

    agents = (
        FixerAgent(),
        NormalizerAgent(),
        AnalystAgent(),
        TrajectoryAgent(),
        AdviserAgent(),
        CoordinatorAgent(),
        NotifierAgent(),
    )

    def __init__(
        self,
        log: OcelLog,
        model: NormativeModel,
        *,
        weekly_counts: dict[str, int] | None = None,
        participant_weekly_counts: dict[str, int] | None = None,
        repeated_rejections: dict[str, int] | None = None,
    ):
        self.log = log
        self.model = model
        self.weekly_counts = weekly_counts or {}
        self.participant_weekly_counts = participant_weekly_counts or {}
        self.repeated_rejections = repeated_rejections or {}

    def _weekly_count(self, work_id: str) -> int:
        if self.participant_weekly_counts:
            total = sum(
                self.participant_weekly_counts.get(participant, 0)
                for participant in participant_ids_for_work(self.log, work_id)
            )
            if total:
                return total
        return self.weekly_counts.get(work_id, 0)

    def run(self, work_ids: Iterable[str] | None = None) -> AgentReport:
        results = conform_log(self.log, self.model, work_ids)
        trajectories = {result.work_id: trajectory_for_work(self.log, result.work_id) for result in results}
        decisions = tuple(
            coordinator_decision(
                result,
                trajectories[result.work_id],
                weekly_count=self._weekly_count(result.work_id),
                repeated_rejections=self.repeated_rejections.get(result.work_id, 0),
            )
            for result in results
        )
        observations: list[AgentObservation] = []
        for agent in self.agents:
            observations.extend(agent.run(self.log, results, trajectories, decisions))
        messages = tuple(
            render_message(decision)
            for decision in decisions
            if decision.intervention != "i0"
        )
        run_id = f"agents-{len(results)}-{sum(decision.utility for decision in decisions):.3f}"
        return AgentReport(
            run_id=run_id,
            decisions=decisions,
            messages=messages,
            observations=tuple(observations),
        )


DEFAULT_TEMPLATE = "{work_id}: {intervention} — {reason}"
FORBIDDEN_PHRASES = ("обязан", "должен немедленно", "провал", "неудачник", "отчислить")


def render_message(
    decision: AgentDecision,
    *,
    template: str = DEFAULT_TEMPLATE,
    forbidden: tuple[str, ...] = FORBIDDEN_PHRASES,
) -> str:
    """Render a deterministic message; fall back to the template on violations."""
    text = template.format(
        work_id=decision.work_id,
        intervention=INTERVENTIONS.get(decision.intervention, decision.intervention),
        reason=decision.reason,
    )
    lowered = text.casefold()
    if any(phrase in lowered for phrase in forbidden):
        return f"{decision.work_id}: {INTERVENTIONS.get(decision.intervention, decision.intervention)}"
    return text


def _deviation_types(result: ConformanceResult) -> set[str]:
    return {step.violation_class or "" for step in result.deviations}


def _u_conf(result: ConformanceResult) -> dict[str, float]:
    classes = _deviation_types(result)
    missing = 1.0 if "missing" in classes else 0.0
    deadline = 1.0 if "deadline" in classes else 0.0
    iteration = 1.0 if "iteration" in classes else 0.0
    order = 1.0 if "order" in classes else 0.0
    low_fitness = max(0.0, min(1.0, (0.75 - result.fitness) / 0.75))
    return {
        "i0": 0.0,
        "i1": deadline,
        "i2": 0.7 * order + 0.3 * missing,
        "i3": 0.7 * iteration + 0.3 * missing,
        "i4": low_fitness,
    }


def _u_traj(metrics: TrajectoryMetrics | None) -> dict[str, float]:
    if metrics is None or metrics.act_count < 3:
        return {key: 0.2 for key in INTERVENTIONS}
    low_intensity = max(0.0, -float(metrics.intensity or 0.0))
    low_regularity = max(0.0, 1.0 - float(metrics.regularity or 0.0))
    return {
        "i0": 0.0,
        "i1": 0.2 * low_regularity,
        "i2": 0.6 * low_intensity,
        "i3": 0.4 * low_regularity + 0.2 * low_intensity,
        "i4": 0.5 * low_intensity,
    }


def coordinator_decision(
    result: ConformanceResult,
    metrics: TrajectoryMetrics | None,
    *,
    weekly_count: int = 0,
    weekly_limit: int = WEEKLY_LIMIT,
    repeated_rejections: int = 0,
) -> AgentDecision:
    u_conf = _u_conf(result)
    u_traj = _u_traj(metrics)
    load = min(1.0, weekly_count / max(1, weekly_limit))
    scored: dict[str, tuple[float, float, float, float]] = {}
    for intervention in INTERVENTIONS:
        u_load = 0.0 if intervention == "i0" else load
        utility = W_CONF * u_conf[intervention] + W_TRAJ * u_traj[intervention] - W_LOAD * u_load
        scored[intervention] = (utility, u_conf[intervention], u_traj[intervention], u_load)
    best = max(scored, key=lambda key: (scored[key][0], -int(key[1:])))
    rule = "max utility above theta"
    if repeated_rejections >= 2:
        best = "i4"
        rule = "escalation after repeated rejection"
    utility, conf, traj, load_value = scored[best]
    if utility < THETA_MIN and repeated_rejections < 2:
        best = "i0"
        utility, conf, traj, load_value = scored["i0"]
        rule = "utility below theta"
    escalation = best == "i4"
    reason = f"fitness={result.fitness:.3f}, deviations={len(result.deviations)}, weekly={weekly_count}"
    return AgentDecision(
        work_id=result.work_id,
        intervention=best,
        utility=round(utility, 6),
        u_conf=round(conf, 6),
        u_traj=round(traj, 6),
        u_load=round(load_value, 6),
        escalation=escalation,
        reason=reason,
        rule=rule,
        data=(
            f"fitness={result.fitness:.6f}",
            f"deviations={len(result.deviations)}",
            f"weekly={weekly_count}",
            f"repeated_rejections={repeated_rejections}",
        ),
    )


def run_agent_cycle(
    log: OcelLog,
    model: NormativeModel,
    *,
    work_ids: Iterable[str] | None = None,
    weekly_counts: dict[str, int] | None = None,
    participant_weekly_counts: dict[str, int] | None = None,
    repeated_rejections: dict[str, int] | None = None,
) -> AgentReport:
    return AgentRuntime(
        log,
        model,
        weekly_counts=weekly_counts,
        participant_weekly_counts=participant_weekly_counts,
        repeated_rejections=repeated_rejections,
    ).run(work_ids)
