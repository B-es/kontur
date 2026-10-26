"""Port for reading a Git history.

The pipeline depends on this protocol, not on the command-line implementation.
A PyDriller-backed adapter can be added later and compared with the CLI one on
the same repository.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


class GitSourceError(RuntimeError):
    """Raised when a Git command fails or returns malformed output."""


@dataclass(frozen=True, slots=True)
class RawFileChange:
    path: str
    old_path: str | None
    change_type: str
    insertions: int = 0
    deletions: int = 0
    is_binary: bool = False


@dataclass(frozen=True, slots=True)
class RawCommit:
    sha: str
    parents: tuple[str, ...]
    author_name: str
    author_email: str
    author_date: str
    committer_date: str
    message: str
    files: tuple[RawFileChange, ...] = ()
    insertions: int = 0
    deletions: int = 0
    branches: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()

    @property
    def is_merge(self) -> bool:
        return len(self.parents) > 1


class GitSource(Protocol):
    def commits(self, rev: str = "HEAD") -> list[RawCommit]:
        """Return commits reachable from ``rev`` in deterministic order."""

    def commit_count(self, rev: str = "HEAD") -> int:
        """Return the number of commits reachable from ``rev``."""
