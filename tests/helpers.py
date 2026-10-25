"""Shared test helpers."""

from __future__ import annotations

import subprocess
from pathlib import Path

from kontur.domain.ocel import OcelLog
from kontur.domain.work import WorkSpec
from kontur.pipeline.normalize import build_ocel
from kontur.ports.git_source import RawCommit, RawFileChange


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return result.stdout


def init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init")
    git(path, "config", "user.name", "Test Student")
    git(path, "config", "user.email", "student@example.com")
    git(path, "config", "commit.gpgsign", "false")
    git(path, "config", "core.autocrlf", "false")
    return path


def commit_file(
    repo: Path,
    name: str,
    content: str,
    message: str = "commit",
) -> None:
    target = repo / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8", newline="\n")
    git(repo, "add", name)
    git(repo, "commit", "-m", message)


def sample_commit(
    sha: str = "a" * 40,
    email: str = "student@example.com",
    message: str = "initial commit",
    files: tuple[RawFileChange, ...] = (),
    insertions: int = 10,
    deletions: int = 2,
    parents: tuple[str, ...] = (),
    author_date: str = "2026-01-15T10:00:00+03:00",
    committer_date: str = "2026-01-15T10:05:00+03:00",
) -> RawCommit:
    return RawCommit(
        sha=sha,
        parents=parents,
        author_name="Test Student",
        author_email=email,
        author_date=author_date,
        committer_date=committer_date,
        message=message,
        files=files,
        insertions=insertions,
        deletions=deletions,
    )


def valid_log() -> OcelLog:
    work = WorkSpec(key="w1", title="Test work")
    files = (
        RawFileChange(
            path="src/main.py",
            old_path=None,
            change_type="added",
            insertions=10,
            deletions=0,
        ),
    )
    return build_ocel([sample_commit(files=files)], work, salt="test")
