"""A small, deterministic multi-agent layer for the content workflow.

The agents do not make irreversible decisions.  They observe *confirmed*
changes and *open* impacts, then produce messages for the human.  This is the
same division of labour as in the thesis: reactive services do the bookkeeping,
cognitive agents interpret and advise, and the coordinator chooses the next
step.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from ..model import AgentMessageDraft, AgentRunResult, Change, Impact
from ..service import ContentProject


@dataclass
class AgentContext:
    project: ContentProject
    changes: list[Change]
    impacts: list[Impact]
    messages: list[AgentMessageDraft] = field(default_factory=list)


class Agent:
    name = "agent"
    role = "assistant"
    kind = "observation"

    def run(self, context: AgentContext) -> list[AgentMessageDraft]:
        raise NotImplementedError


class AnalystAgent(Agent):
    name = "analyst"
    kind = "observation"

    def run(self, context: AgentContext) -> list[AgentMessageDraft]:
        if not context.changes:
            return [
                AgentMessageDraft(
                    agent=self.name,
                    role=self.role,
                    kind=self.kind,
                    message=(
                        "Подтверждённых семантических изменений пока нет. "
                        "Кандидаты ждут решения человека на странице «Изменения»."
                    ),
                )
            ]
        by_type: dict[str, int] = {}
        by_severity: dict[str, int] = {}
        for change in context.changes:
            by_type[change.change_type] = by_type.get(change.change_type, 0) + 1
            by_severity[change.severity] = by_severity.get(change.severity, 0) + 1
        types = ", ".join(f"{key}: {value}" for key, value in sorted(by_type.items()))
        severities = ", ".join(
            f"{key}: {value}" for key, value in sorted(by_severity.items())
        )
        latest = context.changes[0]
        return [
            AgentMessageDraft(
                agent=self.name,
                role=self.role,
                kind=self.kind,
                message=(
                    f"Подтверждено изменений: {len(context.changes)} ({types}). "
                    f"По важности: {severities}. "
                    f"Последнее: «{latest.heading_path}» — {latest.summary}."
                ),
            )
        ]


class ImpactAgent(Agent):
    name = "impact"
    kind = "impact"

    def run(self, context: AgentContext) -> list[AgentMessageDraft]:
        if not context.impacts:
            return [
                AgentMessageDraft(
                    agent=self.name,
                    role=self.role,
                    kind=self.kind,
                    message="Открытых воздействий нет: подтверждённые изменения не затронули другие документы.",
                )
            ]
        by_target: dict[str, int] = {}
        for impact in context.impacts:
            by_target[impact.target_path] = by_target.get(impact.target_path, 0) + 1
        targets = "; ".join(
            f"{target} ({count})" for target, count in sorted(by_target.items())
        )
        high = [impact for impact in context.impacts if impact.severity == "high"]
        suffix = f" Высокий приоритет: {len(high)}." if high else ""
        return [
            AgentMessageDraft(
                agent=self.name,
                role=self.role,
                kind=self.kind,
                message=f"Открытые воздействия: {len(context.impacts)}. Цели: {targets}.{suffix}",
            )
        ]


class AdviserAgent(Agent):
    name = "adviser"
    kind = "recommendation"

    def run(self, context: AgentContext) -> list[AgentMessageDraft]:
        if not context.impacts:
            message = (
                "Сначала подтвердите или отклоните кандидаты изменений: "
                "без подтверждения воздействия не создаются."
            )
        else:
            first = sorted(
                context.impacts,
                key=lambda item: (item.priority, item.id),
            )[0]
            message = (
                f"Начните с «{first.target_path}» ({first.target_heading}): "
                f"{first.recommendation} Причина: {first.reason}"
            )
        return [AgentMessageDraft(agent=self.name, role=self.role, kind=self.kind, message=message)]


class CoordinatorAgent(Agent):
    name = "coordinator"
    kind = "coordination"

    def run(self, context: AgentContext) -> list[AgentMessageDraft]:
        high_open = [impact for impact in context.impacts if impact.severity == "high"]
        if high_open:
            message = (
                f"Приоритет: закрыть {len(high_open)} воздействий высокого уровня. "
                "Выбор: i2 — методологическая подсказка автору; эскалация не требуется."
            )
        elif context.impacts:
            message = (
                f"Приоритет: обработать {len(context.impacts)} открытых воздействий. "
                "Выбор: i1 — напоминание; эскалация не требуется."
            )
        elif context.changes:
            message = (
                "Изменения подтверждены, но воздействий нет. "
                "Выбор: i0 — наблюдение; следующий цикл после следующего сохранения."
            )
        else:
            message = "Нет подтверждённых изменений. Выбор: i0 — наблюдение."
        return [AgentMessageDraft(agent=self.name, role=self.role, kind=self.kind, message=message)]


class NotifierAgent(Agent):
    name = "notifier"
    kind = "notification"

    def run(self, context: AgentContext) -> list[AgentMessageDraft]:
        if not context.impacts:
            return []
        targets = ", ".join(sorted({impact.target_path for impact in context.impacts}))
        return [
            AgentMessageDraft(
                agent=self.name,
                role=self.role,
                kind=self.kind,
                message=(
                    f"Черновик уведомления (не отправлен): после подтверждённых изменений "
                    f"проверьте {targets}. Отправка появится на следующем этапе."
                ),
            )
        ]


class AgentRuntime:
    def __init__(self, project: ContentProject) -> None:
        self.project = project
        self.agents: tuple[Agent, ...] = (
            AnalystAgent(),
            ImpactAgent(),
            AdviserAgent(),
            CoordinatorAgent(),
            NotifierAgent(),
        )

    def run(self) -> AgentRunResult:
        changes = self.project.list_changes(status="confirmed", limit=50)
        impacts = self.project.list_impacts(status="open")
        context = AgentContext(project=self.project, changes=changes, impacts=impacts)
        for agent in self.agents:
            context.messages.extend(agent.run(context))
        run_id = f"run_{uuid.uuid4().hex[:12]}"
        stored = self.project.store.add_agent_messages(run_id, context.messages)
        summary = "\n\n".join(
            f"[{message.agent}] {message.message}" for message in stored
        )
        return AgentRunResult(run_id=run_id, messages=tuple(context.messages), summary=summary)
