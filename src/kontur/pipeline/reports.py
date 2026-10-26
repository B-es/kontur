"""Work card and experiment reports (S7)."""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from .agents import AgentDecision
from .conformance import ConformanceResult
from .trajectory import TrajectoryMetrics


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class WorkCard:
    work_id: str
    generated_at: str
    fitness: float | None
    cost: float | None
    c0: float | None
    deviations: int
    act_count: int
    intensity: float | None
    role_entropy: float | None
    regularity: float | None
    intervention: str | None
    quality: dict[str, object]

    def to_dict(self) -> dict[str, object]:
        return {
            "work_id": self.work_id,
            "generated_at": self.generated_at,
            "conformance": {
                "fitness": self.fitness,
                "cost": self.cost,
                "c0": self.c0,
                "deviations": self.deviations,
            },
            "trajectory": {
                "act_count": self.act_count,
                "intensity": self.intensity,
                "role_entropy": self.role_entropy,
                "regularity": self.regularity,
            },
            "intervention": self.intervention,
            "quality": self.quality,
        }


def build_work_card(
    work_id: str,
    conformance: ConformanceResult | None,
    trajectory: TrajectoryMetrics | None,
    decision: AgentDecision | None = None,
    *,
    quality: dict[str, object] | None = None,
) -> WorkCard:
    return WorkCard(
        work_id=work_id,
        generated_at=_now(),
        fitness=conformance.fitness if conformance else None,
        cost=conformance.cost if conformance else None,
        c0=conformance.c0 if conformance else None,
        deviations=len(conformance.deviations) if conformance else 0,
        act_count=trajectory.act_count if trajectory else 0,
        intensity=trajectory.intensity if trajectory else None,
        role_entropy=trajectory.role_entropy if trajectory else None,
        regularity=trajectory.regularity if trajectory else None,
        intervention=decision.intervention if decision else None,
        quality=quality or {},
    )


def write_work_cards_json(cards: Iterable[WorkCard], path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = [card.to_dict() for card in cards]
    target.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def write_work_cards_markdown(cards: Iterable[WorkCard], path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Карточки работ", ""]
    for card in cards:
        lines.extend(
            [
                f"## {card.work_id}",
                "",
                f"- Сформирована: {card.generated_at}",
                f"- Соответствие: {card.fitness if card.fitness is not None else '—'}",
                f"- Отклонений: {card.deviations}",
                f"- Актов: {card.act_count}",
                f"- Интенсивность I: {card.intensity if card.intensity is not None else '—'}",
                f"- Энтропия ролей H: {card.role_entropy if card.role_entropy is not None else '—'}",
                f"- Регулярность R: {card.regularity if card.regularity is not None else '—'}",
                f"- Вмешательство: {card.intervention or '—'}",
                "",
            ]
        )
    target.write_text("\n".join(lines), encoding="utf-8")


def write_deviations_csv(results: Iterable[ConformanceResult], path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter=";")
        writer.writerow(["work_id", "kind", "event_id", "transition_id", "label", "class", "cost"])
        for result in results:
            for step in result.deviations:
                writer.writerow(
                    [
                        result.work_id,
                        step.kind,
                        step.event_id or "",
                        step.transition_id or "",
                        step.transition_label or step.event_type or "",
                        step.violation_class or "",
                        f"{step.cost:.6f}",
                    ]
                )


def write_work_cards_xlsx(cards: Iterable[WorkCard], path: str | Path) -> None:
    from openpyxl import Workbook

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Работы"
    sheet.append(
        [
            "work_id",
            "fitness",
            "deviations",
            "act_count",
            "intensity",
            "role_entropy",
            "regularity",
            "intervention",
        ]
    )
    for card in cards:
        sheet.append(
            [
                card.work_id,
                card.fitness,
                card.deviations,
                card.act_count,
                card.intensity,
                card.role_entropy,
                card.regularity,
                card.intervention,
            ]
        )
    workbook.save(target)
