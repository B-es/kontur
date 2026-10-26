"""Incremental extraction cursor (S1)."""

from __future__ import annotations

import json
from dataclasses import dataclass, asdict
from pathlib import Path


@dataclass(frozen=True, slots=True)
class ExtractionCursor:
    platform: str = ""
    repo: str = ""
    last_updated: str = ""
    last_sha: str = ""
    page: int = 1

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    @classmethod
    def load(cls, path: str | Path) -> "ExtractionCursor":
        target = Path(path)
        if not target.exists():
            return cls()
        data = json.loads(target.read_text(encoding="utf-8"))
        return cls(
            platform=str(data.get("platform", "")),
            repo=str(data.get("repo", "")),
            last_updated=str(data.get("last_updated", "")),
            last_sha=str(data.get("last_sha", "")),
            page=int(data.get("page", 1)),
        )

    def save(self, path: str | Path) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

    def advance(self, *, last_updated: str = "", last_sha: str = "", page: int = 1) -> "ExtractionCursor":
        return ExtractionCursor(
            platform=self.platform,
            repo=self.repo,
            last_updated=last_updated or self.last_updated,
            last_sha=last_sha or self.last_sha,
            page=max(1, page),
        )
