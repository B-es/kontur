"""Persistent extraction error journal (FR-1.5)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class JournalEntry:
    at: str
    work: str
    source: str
    stage: str
    error: str

    def to_dict(self) -> dict[str, str]:
        return {
            "at": self.at,
            "work": self.work,
            "source": self.source,
            "stage": self.stage,
            "error": self.error,
        }


class ExtractionJournal:
    """Append-only JSONL journal; no event is lost on a failed extraction."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def append(self, *, work: str, source: str, stage: str, error: str) -> JournalEntry:
        entry = JournalEntry(at=_now(), work=work, source=source, stage=stage, error=error)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(entry.to_dict(), ensure_ascii=False, sort_keys=True) + "\n")
        return entry

    def read(self) -> list[JournalEntry]:
        if not self.path.exists():
            return []
        result: list[JournalEntry] = []
        with self.path.open("r", encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                data = json.loads(line)
                result.append(
                    JournalEntry(
                        at=str(data.get("at", "")),
                        work=str(data.get("work", "")),
                        source=str(data.get("source", "")),
                        stage=str(data.get("stage", "")),
                        error=str(data.get("error", "")),
                    )
                )
        return result
