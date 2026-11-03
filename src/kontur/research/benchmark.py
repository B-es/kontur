"""Deterministic demonstration bench for H1--H4.

These are *synthetic* cases, not the thesis pilot.  Every number is computed
from the same objects and alignments that the prototype uses; the web page
labels the bench as synthetic and separates it from empirical validation.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Iterable

from ..domain.normative import (
    ViolationWeights,
    load_builtin_model,
)
from ..domain.ocel import (
    Attribute,
    EventObjectLink,
    OcelEvent,
    OcelLog,
    OcelObject,
)
from ..pipeline.agents import INTERVENTIONS, coordinator_decision
from ..pipeline.conformance import ConformanceResult, conform_work
from ..pipeline.trajectory import Act, metrics_from_acts

# name -> (sequence tokens, expert_problem label, expert_score)
CASES: tuple[tuple[str, tuple[str, ...], int, int], ...] = (
    ("normal-1", ("commit", "review", "merge"), 0, 5),
    ("normal-2", ("commit", "commit", "review", "merge"), 0, 5),
    ("normal-3", ("commit", "commit", "commit", "review", "merge"), 0, 4),
    ("missing-review", ("commit", "merge"), 1, 2),
    ("missing-merge", ("commit", "review"), 1, 2),
    ("order", ("review", "commit", "merge"), 1, 1),
    ("extra-after-merge", ("commit", "review", "merge", "commit"), 1, 2),
    ("no-commit", ("review", "merge"), 1, 1),
    ("rejected-review", ("commit", "review_bad", "merge"), 1, 2),
    ("many-commits", ("commit", "commit", "commit", "commit", "review", "merge"), 0, 4),
)

EVENT_TYPE_MAP = {
    "commit": "commit",
    "review": "review_submit",
    "review_bad": "review_submit",
    "merge": "pr_merge",
}


def _utc(minute: int) -> str:
    base = datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc)
    return (base + timedelta(minutes=minute)).isoformat().replace("+00:00", "Z")


def build_demo_log() -> OcelLog:
    log = OcelLog(
        object_types={"work": (), "student": (), "review": ()},
        event_types={
            "commit": (),
            "review_submit": (),
            "pr_merge": (),
        },
    )
    for index, (name, tokens, _problem, _score) in enumerate(CASES):
        work = f"work-{name}"
        student = f"student-{name}"
        review = f"review-{name}"
        log.add_object(OcelObject(work, "work", (Attribute("title", name),)))
        log.add_object(OcelObject(student, "student", (Attribute("pseudonym", "student-01"),)))
        log.add_object(
            OcelObject(
                review,
                "review",
                (Attribute("verdict", "request_changes" if "review_bad" in tokens else "approved"),),
            )
        )
        for offset, token in enumerate(tokens):
            event_type = EVENT_TYPE_MAP[token]
            links: list[EventObjectLink] = []
            if event_type == "commit":
                links = [
                    EventObjectLink(student, "author"),
                    EventObjectLink(work, "relates_to_work"),
                ]
            elif event_type == "review_submit":
                links = [
                    EventObjectLink(review, "review"),
                    EventObjectLink(work, "relates_to_work"),
                ]
            else:
                links = [EventObjectLink(work, "relates_to_work")]
            log.add_event(
                OcelEvent(
                    id=f"{name}-{offset}",
                    type=event_type,
                    time=_utc(index * 5 + offset * 10),
                    attributes=(Attribute("source", "synthetic"),),
                    links=tuple(links),
                )
            )
    return log


def _rank(values: Iterable[float]) -> list[float]:
    items = list(values)
    order = sorted(range(len(items)), key=lambda i: items[i])
    ranks = [0.0] * len(items)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and items[order[j + 1]] == items[order[i]]:
            j += 1
        average = (i + j) / 2 + 1
        for k in range(i, j + 1):
            ranks[order[k]] = average
        i = j + 1
    return ranks


def _spearman(x: Iterable[float], y: Iterable[float]) -> float:
    rx, ry = _rank(x), _rank(y)
    n = len(rx)
    if n < 2:
        return 0.0
    mx, my = sum(rx) / n, sum(ry) / n
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry, strict=True))
    dx = sum((a - mx) ** 2 for a in rx) ** 0.5
    dy = sum((b - my) ** 2 for b in ry) ** 0.5
    return num / (dx * dy) if dx and dy else 0.0


def _auc(scores: list[float], labels: list[int]) -> float:
    positives = [s for s, label in zip(scores, labels, strict=True) if label == 1]
    negatives = [s for s, label in zip(scores, labels, strict=True) if label == 0]
    if not positives or not negatives:
        return 0.0
    wins = 0.0
    for pos in positives:
        for neg in negatives:
            if pos > neg:
                wins += 1.0
            elif pos == neg:
                wins += 0.5
    return wins / (len(positives) * len(negatives))


def _acts_for(name: str, tokens: tuple[str, ...]) -> list[Act]:
    acts: list[Act] = []
    for offset, token in enumerate(tokens):
        role = "r3" if token.startswith("review") else "r1"
        start = _utc(offset * 10)
        end = _utc(offset * 10 + 1)
        acts.append(Act(role, EVENT_TYPE_MAP[token], name, start, end, (f"{name}-{offset}",)))
    return acts


def build_benchmark() -> dict[str, object]:
    log = build_demo_log()
    model = load_builtin_model()
    unweighted = replace(
        model,
        weights=ViolationWeights(order=1.0, missing=1.0, deadline=1.0, iteration=1.0, beta=0.0, delta=0.0),
    )

    rows: list[dict[str, object]] = []
    weighted_risk: list[float] = []
    unweighted_risk: list[float] = []
    labels: list[int] = []
    trajectory_rows: list[dict[str, object]] = []
    expert_scores: list[float] = []
    intensity_scores: list[float] = []
    activity_scores: list[float] = []
    decisions: list[dict[str, object]] = []

    for name, tokens, problem, expert in CASES:
        work = f"work-{name}"
        weighted = conform_work(log, work, model)
        plain = conform_work(log, work, unweighted)
        trajectory = metrics_from_acts(work, _acts_for(name, tokens))
        decision = coordinator_decision(weighted, trajectory)
        labels.append(problem)
        weighted_risk.append(1.0 - weighted.fitness)
        unweighted_risk.append(1.0 - plain.fitness)
        expert_scores.append(float(expert))
        intensity_scores.append(float(trajectory.intensity or 0.0))
        activity_scores.append(float(len(tokens)))
        rows.append(
            {
                "case": name,
                "sequence": list(tokens),
                "problem": bool(problem),
                "expert_score": expert,
                "weighted_fitness": round(weighted.fitness, 4),
                "unweighted_fitness": round(plain.fitness, 4),
                "weighted_cost": round(weighted.cost, 4),
                "unweighted_cost": round(plain.cost, 4),
                "deviations": len(weighted.deviations),
                "intensity": round(float(trajectory.intensity or 0.0), 4),
                "regularity": round(float(trajectory.regularity or 0.0), 4),
                "intervention": decision.intervention,
            }
        )
        trajectory_rows.append(
            {
                "case": name,
                "acts": trajectory.act_count,
                "intensity": round(float(trajectory.intensity or 0.0), 4),
                "role_entropy": round(float(trajectory.role_entropy or 0.0), 4),
                "regularity": round(float(trajectory.regularity or 0.0), 4),
                "expert_score": expert,
            }
        )
        decisions.append(
            {
                "case": name,
                "intervention": decision.intervention,
                "utility": decision.utility,
                "escalation": decision.escalation,
                "reason": decision.reason,
            }
        )

    links = sum(len(event.links) for event in log.events.values())
    multi = sum(1 for event in log.events.values() if len(event.links) > 1)
    h1 = {
        "events": len(log.events),
        "objects": len(log.objects),
        "event_object_links": links,
        "multi_object_events": multi,
        "multi_object_share": round(multi / max(1, len(log.events)), 4),
        "average_objects_per_event": round(links / max(1, len(log.events)), 4),
        "xes_traces": len(CASES),
        "xes_events": len(log.events),
        "xes_lost_links": links - len(log.events),
        "ocel_analysis_questions": 6,
        "xes_analysis_questions": 3,
        "questions": [
            "кто автор события",
            "какой артефакт изменён",
            "какое ревью связано с PR",
            "какие события относятся к одной итерации",
            "как связаны работа и участник",
            "какие объекты участвуют в одном событии",
        ],
    }
    h2 = {
        "weighted_auc": round(_auc(weighted_risk, labels), 4),
        "unweighted_auc": round(_auc(unweighted_risk, labels), 4),
        "weighted_separation": round(
            sum(w for w, label in zip(weighted_risk, labels, strict=True) if label)
            / max(1, sum(labels))
            - sum(w for w, label in zip(weighted_risk, labels, strict=True) if not label)
            / max(1, len(labels) - sum(labels)),
            4,
        ),
        "cases": rows,
        "note": "синтетическая разметка; AUC — демонстрация механики, не результат пилота",
    }
    h3 = {
        "intensity_spearman": round(_spearman(intensity_scores, expert_scores), 4),
        "activity_spearman": round(_spearman(activity_scores, expert_scores), 4),
        "cases": trajectory_rows,
        "note": "экспертная оценка в демо-стенде условная; реальная — в пилоте",
    }
    counts: dict[str, int] = {}
    for item in decisions:
        key = str(item["intervention"])
        counts[key] = counts.get(key, 0) + 1
    h4 = {
        "interventions": {key: counts.get(key, 0) for key in INTERVENTIONS},
        "active_share": round(
            sum(count for key, count in counts.items() if key != "i0") / max(1, len(decisions)),
            4,
        ),
        "cases": decisions,
        "note": "offline-реплей решений; эффект интервенций требует этапа B",
    }
    return {
        "h1": h1,
        "h2": h2,
        "h3": h3,
        "h4": h4,
        "cases": rows,
        "synthetic": True,
    }
