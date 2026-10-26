"""End-to-end extraction of one work from a Git repository."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from ..adapters.git_cli import GitCliSource
from ..domain.ocel import OcelLog
from ..domain.security import AliasVault
from ..domain.work import WorkSpec
from ..ports.git_source import GitSource
from .normalize import build_ocel


@dataclass(frozen=True, slots=True)
class ExtractionResult:
    log: OcelLog
    repo: Path
    rev: str
    commits_in_git: int
    commits_extracted: int
    duration_seconds: float
    warnings: tuple[str, ...]

    @property
    def completeness(self) -> float:
        if self.commits_in_git == 0:
            return 1.0
        return self.commits_extracted / self.commits_in_git


def extract_repository(
    repo: str | Path,
    work: WorkSpec,
    rev: str = "HEAD",
    salt: str = "",
    source: GitSource | None = None,
    alias_vault: AliasVault | None = None,
) -> ExtractionResult:
    started = time.monotonic()
    git_source = source or GitCliSource(repo)
    commits = git_source.commits(rev)
    log = build_ocel(commits, work, salt=salt, alias_vault=alias_vault)
    duration = time.monotonic() - started
    commits_in_git = git_source.commit_count(rev)

    warnings: list[str] = []
    merge_count = sum(1 for commit in commits if commit.is_merge)
    if merge_count:
        warnings.append(
            f"{merge_count} merge commit(s): file-level changes are not extracted yet"
        )
    if commits_in_git != len(commits):
        warnings.append(
            f"git rev-list reports {commits_in_git} commit(s), extracted {len(commits)}"
        )

    return ExtractionResult(
        log=log,
        repo=Path(repo).resolve(),
        rev=rev,
        commits_in_git=commits_in_git,
        commits_extracted=len(commits),
        duration_seconds=round(duration, 6),
        warnings=tuple(warnings),
    )
