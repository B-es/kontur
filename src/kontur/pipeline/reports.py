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
    error: str = ""
    intervention_history: tuple[dict[str, object], ...] = ()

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
            "interventions": list(self.intervention_history),
            "quality": self.quality,
            "error": self.error,
        }


def build_work_card(
    work_id: str,
    conformance: ConformanceResult | None,
    trajectory: TrajectoryMetrics | None,
    decision: AgentDecision | None = None,
    *,
    quality: dict[str, object] | None = None,
    history: Iterable[dict[str, object]] | None = None,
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
        error=conformance.error if conformance else "",
        intervention_history=tuple(history or ()),
    )


@dataclass(frozen=True, slots=True)
class StreamSummary:
    generated_at: str
    work_count: int
    mean_fitness: float | None
    risk_share: float
    risk_threshold: float
    deviations_by_class: dict[str, int]
    mean_intensity: float | None
    mean_regularity: float | None
    interventions: dict[str, int]

    def to_dict(self) -> dict[str, object]:
        return {
            "generated_at": self.generated_at,
            "work_count": self.work_count,
            "mean_fitness": self.mean_fitness,
            "risk_share": self.risk_share,
            "risk_threshold": self.risk_threshold,
            "deviations_by_class": self.deviations_by_class,
            "mean_intensity": self.mean_intensity,
            "mean_regularity": self.mean_regularity,
            "interventions": self.interventions,
        }


def build_stream_summary(
    cards: Iterable[WorkCard],
    results: Iterable[ConformanceResult] | None = None,
    *,
    risk_threshold: float = 0.6,
) -> StreamSummary:
    card_list = list(cards)
    result_list = list(results or [])
    fitnesses = [card.fitness for card in card_list if card.fitness is not None]
    risk = [value for value in fitnesses if value < risk_threshold]
    by_class: dict[str, int] = {}
    for result in result_list:
        for step in result.deviations:
            key = step.violation_class or "unknown"
            by_class[key] = by_class.get(key, 0) + 1
    intensities = [card.intensity for card in card_list if card.intensity is not None]
    regularities = [card.regularity for card in card_list if card.regularity is not None]
    interventions: dict[str, int] = {}
    for card in card_list:
        key = card.intervention or "none"
        interventions[key] = interventions.get(key, 0) + 1
    return StreamSummary(
        generated_at=_now(),
        work_count=len(card_list),
        mean_fitness=(sum(fitnesses) / len(fitnesses)) if fitnesses else None,
        risk_share=(len(risk) / len(fitnesses)) if fitnesses else 0.0,
        risk_threshold=risk_threshold,
        deviations_by_class=dict(sorted(by_class.items())),
        mean_intensity=(sum(intensities) / len(intensities)) if intensities else None,
        mean_regularity=(sum(regularities) / len(regularities)) if regularities else None,
        interventions=dict(sorted(interventions.items())),
    )


def write_stream_summary(summary: StreamSummary, path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(summary.to_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def write_experiment_protocol(
    path: str | Path,
    *,
    model_id: str,
    dataset_version: str,
    parameters: dict[str, object],
    cards: Iterable[WorkCard],
    run_id: str = "",
) -> None:
    card_list = list(cards)
    payload = {
        "generated_at": _now(),
        "system": "kontur 0.1.0",
        "model_id": model_id,
        "dataset_version": dataset_version,
        "run_id": run_id,
        "parameters": parameters,
        "work_count": len(card_list),
        "works": [card.work_id for card in card_list],
    }
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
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
                f"- История интервенций: {len(card.intervention_history)}",
                "",
            ]
        )
    target.write_text("\n".join(lines), encoding="utf-8")


def write_deviations_csv(results: Iterable[ConformanceResult], path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter=";")
        writer.writerow(["work_id", "kind", "event_id", "transition_id", "label", "class", "cost", "object_ids"])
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
                        ",".join(step.object_ids),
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
            "interventions_count",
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
                len(card.intervention_history),
            ]
        )
    workbook.save(target)
