"""Git history adapter backed by the ``git`` command-line client.

The adapter is intentionally verbose: it runs one extra command per commit to
obtain file-level statistics.  For the first vertical slice this is acceptable
and easy to audit; a later version will use a single ``git log --raw
--numstat -z`` pass, and a PyDriller adapter will serve as a differential
oracle.
"""

from __future__ import annotations

import subprocess
from datetime import datetime, timezone
from pathlib import Path

from ..ports.git_source import GitSourceError, RawCommit, RawFileChange

_FIELD = "\x1f"
# NUL cannot be passed through a Windows command line, so use the ASCII
# record-separator character instead.  It is vanishingly unlikely in commit
# metadata and, unlike NUL, survives CreateProcess.
_RECORD = "\x1e"


class GitCliSource:
    def __init__(self, repo: str | Path, git_executable: str = "git") -> None:
        self.repo = Path(repo).resolve()
        self.git_executable = git_executable
        self._check_repository()

    def _check_repository(self) -> None:
        if not self.repo.exists():
            raise GitSourceError(f"repository path does not exist: {self.repo}")
        result = self._run(["rev-parse", "--git-dir"], check=False)
        if result.returncode != 0:
            raise GitSourceError(f"not a Git repository: {self.repo}")
        top = self._run(["rev-parse", "--show-toplevel"], check=False)
        if top.returncode != 0:
            raise GitSourceError(f"not a Git repository: {self.repo}")
        top_level = Path(top.stdout.decode("utf-8", errors="replace").strip()).resolve()
        if top_level != self.repo:
            raise GitSourceError(
                f"not a repository root: {self.repo} (repository root is {top_level})"
            )

    def _run(self, args: list[str], check: bool = True) -> subprocess.CompletedProcess[bytes]:
        try:
            result = subprocess.run(
                [self.git_executable, "-C", str(self.repo), *args],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )
        except FileNotFoundError as exc:
            raise GitSourceError(f"git executable not found: {self.git_executable}") from exc
        if check and result.returncode != 0:
            stderr = result.stderr.decode("utf-8", errors="replace").strip()
            raise GitSourceError(f"git {' '.join(args)} failed: {stderr}")
        return result

    def commit_count(self, rev: str = "HEAD") -> int:
        result = self._run(["rev-list", "--count", rev])
        text = result.stdout.decode("ascii", errors="replace").strip()
        try:
            return int(text)
        except ValueError as exc:
            raise GitSourceError(f"unexpected git rev-list output: {text!r}") from exc

    def commits(self, rev: str = "HEAD") -> list[RawCommit]:
        pretty = _FIELD.join(["%H", "%P", "%an", "%ae", "%aI", "%cI", "%B"]) + _RECORD
        result = self._run(
            [
                "log",
                "--reverse",
                "--topo-order",
                "--date=iso-strict",
                f"--pretty=format:{pretty}",
                rev,
            ]
        )
        text = result.stdout.decode("utf-8", errors="replace")
        records = [record for record in text.split(_RECORD) if record.strip()]
        branches, tags = self._refs()
        commits: list[RawCommit] = []
        for record in records:
            fields = record.lstrip("\n").split(_FIELD, 6)
            if len(fields) != 7:
                raise GitSourceError(f"unexpected git log record: {record[:200]!r}")
            sha, parents_raw, author_name, author_email, author_date, committer_date, message = fields
            parents = tuple(parent for parent in parents_raw.split() if parent)
            is_merge = len(parents) > 1
            files = self._file_changes(sha, is_merge=is_merge)
            commits.append(
                RawCommit(
                    sha=sha,
                    parents=parents,
                    author_name=author_name,
                    author_email=author_email,
                    author_date=author_date,
                    committer_date=committer_date,
                    message=message.rstrip("\n"),
                    files=files,
                    insertions=sum(change.insertions for change in files),
                    deletions=sum(change.deletions for change in files),
                    branches=branches.get(sha, ()),
                    tags=tags.get(sha, ()),
                )
            )
        # Keep Git's topo-order.  A secondary sort by SHA would reorder commits
        # created within the same second and break the reverse-chronological
        # contract; sort stably by committer time only.
        commits.sort(key=lambda commit: _utc_key(commit.committer_date))
        return commits

    def _refs(self) -> tuple[dict[str, tuple[str, ...]], dict[str, tuple[str, ...]]]:
        """Map commit SHA to local branches and tags without extra process per commit."""
        result = self._run(
            [
                "for-each-ref",
                "--format=%(objectname) %(*objectname) %(refname)",
                "refs/heads",
                "refs/tags",
            ]
        )
        branches: dict[str, list[str]] = {}
        tags: dict[str, list[str]] = {}
        for line in result.stdout.decode("utf-8", errors="replace").splitlines():
            parts = line.split(" ", 2)
            if len(parts) != 3:
                continue
            object_sha, peeled_sha, ref = parts
            sha = peeled_sha or object_sha
            name = ref.split("/", 2)[-1]
            if ref.startswith("refs/heads/"):
                branches.setdefault(sha, []).append(name)
            elif ref.startswith("refs/tags/"):
                tags.setdefault(sha, []).append(name)
        return (
            {sha: tuple(sorted(set(names))) for sha, names in branches.items()},
            {sha: tuple(sorted(set(names))) for sha, names in tags.items()},
        )

    def _file_changes(self, sha: str, is_merge: bool) -> tuple[RawFileChange, ...]:
        # ``git diff-tree`` without ``-m`` shows no files for a merge.  Merge
        # commits are kept as events but their file list is left empty; the
        # quality report calls this out explicitly.
        if is_merge:
            return ()
        statuses = self._name_status(sha)
        stats = self._numstat(sha)
        changes: list[RawFileChange] = []
        for path, old_path, change_type in statuses:
            insertions, deletions, is_binary = stats.get(path, (0, 0, False))
            changes.append(
                RawFileChange(
                    path=path,
                    old_path=old_path,
                    change_type=change_type,
                    insertions=insertions,
                    deletions=deletions,
                    is_binary=is_binary,
                )
            )
        return tuple(changes)

    def _name_status(self, sha: str) -> list[tuple[str, str | None, str]]:
        result = self._run(
            ["diff-tree", "--no-commit-id", "--name-status", "-r", "-z", "--root", "--find-renames", sha]
        )
        tokens = result.stdout.decode("utf-8", errors="replace").split("\x00")
        changes: list[tuple[str, str | None, str]] = []
        index = 0
        while index < len(tokens):
            status = tokens[index]
            index += 1
            if not status:
                continue
            code = status[0]
            if code in ("R", "C"):
                if index + 1 >= len(tokens):
                    raise GitSourceError(f"truncated rename record for {sha}")
                old_path = tokens[index]
                new_path = tokens[index + 1]
                index += 2
                change_type = "renamed" if code == "R" else "copied"
                changes.append((new_path, old_path, change_type))
            else:
                if index >= len(tokens):
                    raise GitSourceError(f"truncated status record for {sha}")
                path = tokens[index]
                index += 1
                change_type = {
                    "A": "added",
                    "D": "deleted",
                    "M": "modified",
                    "T": "type_changed",
                    "U": "unmerged",
                }.get(code, "unknown")
                changes.append((path, None, change_type))
        return changes

    def _numstat(self, sha: str) -> dict[str, tuple[int, int, bool]]:
        result = self._run(
            ["show", "--numstat", "--format=", "--find-renames", "-z", sha]
        )
        tokens = result.stdout.decode("utf-8", errors="replace").split("\x00")
        stats: dict[str, tuple[int, int, bool]] = {}
        index = 0
        while index < len(tokens):
            token = tokens[index]
            index += 1
            if not token or "\t" not in token:
                continue
            parts = token.split("\t", 2)
            if len(parts) != 3:
                continue
            added_raw, deleted_raw, path = parts
            if path == "":
                if index + 1 >= len(tokens):
                    raise GitSourceError(f"truncated numstat rename record for {sha}")
                # -z rename form: <add>\t<del>\t\0<old>\0<new>\0
                path = tokens[index + 1]
                index += 2
            is_binary = added_raw == "-" or deleted_raw == "-"
            insertions = 0 if is_binary else int(added_raw)
            deletions = 0 if is_binary else int(deleted_raw)
            stats[path] = (insertions, deletions, is_binary)
        return stats


def _utc_key(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)
