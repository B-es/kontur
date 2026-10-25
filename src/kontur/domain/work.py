"""The unit of analysis: an educational or research work."""

from __future__ import annotations

from dataclasses import dataclass

from .ids import stable_id

WORK_KINDS = ("educational", "research")


@dataclass(frozen=True, slots=True)
class WorkSpec:
    key: str
    title: str
    kind: str = "educational"
    deadline: str | None = None

    def __post_init__(self) -> None:
        if not self.key:
            raise ValueError("work key must not be empty")
        if not self.title:
            raise ValueError("work title must not be empty")
        if self.kind not in WORK_KINDS:
            raise ValueError(f"work kind must be one of {WORK_KINDS}, got {self.kind!r}")

    @property
    def id(self) -> str:
        return stable_id("work", self.key)
