"""Platform-independent pull-request/review/issue/CI source port (S1)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Protocol


class PlatformSourceError(RuntimeError):
    """Raised when a platform API call fails."""


@dataclass(frozen=True, slots=True)
class PlatformPullRequest:
    number: int
    title: str
    state: str
    author: str
    created_at: str
    updated_at: str
    merged_at: str | None = None
    closed_at: str | None = None
    head_sha: str = ""
    base_ref: str = ""
    url: str = ""
    body: str = ""


@dataclass(frozen=True, slots=True)
class PlatformReview:
    id: str
    pr_number: int
    author: str
    state: str
    submitted_at: str | None
    body: str = ""


@dataclass(frozen=True, slots=True)
class PlatformComment:
    id: str
    pr_number: int | None
    author: str
    created_at: str
    body: str = ""


@dataclass(frozen=True, slots=True)
class PlatformIssue:
    number: int
    title: str
    state: str
    author: str
    created_at: str
    updated_at: str
    closed_at: str | None = None
    body: str = ""


@dataclass(frozen=True, slots=True)
class PlatformRun:
    id: str
    pr_number: int | None
    name: str
    status: str
    conclusion: str | None
    created_at: str
    head_sha: str = ""


class PlatformSource(Protocol):
    name: str
    repo: str

    def pull_requests(self, since: str | None = None) -> Iterable[PlatformPullRequest]: ...

    def reviews(self, pr_number: int) -> Iterable[PlatformReview]: ...

    def comments(self, pr_number: int) -> Iterable[PlatformComment]: ...

    def issues(self, since: str | None = None) -> Iterable[PlatformIssue]: ...

    def workflow_runs(self, pr_number: int) -> Iterable[PlatformRun]: ...
