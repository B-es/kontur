"""Optional PyDriller-backed Git source (ТЗ §4.6 reference stack).

The dependency-free ``GitCliSource`` is the default because it is portable and
fast enough for the benchmark.  This adapter exists so the prototype can be
run with the stack mandated by the ТЗ when PyDriller is installed and the
caller explicitly selects it.
"""

from __future__ import annotations

from pathlib import Path

from ..ports.git_source import GitSourceError, RawCommit, RawFileChange

try:  # PyDriller is an optional reference dependency
    from pydriller import Repository
except Exception:  # pragma: no cover - exercised only without PyDriller
    Repository = None  # type: ignore[assignment]


def available() -> bool:
    return Repository is not None


def _modification(modified) -> RawFileChange:
    change_type = getattr(modified, "change_type", None)
    name = getattr(change_type, "name", "") or str(change_type or "")
    mapping = {
        "ADD": "added",
        "DELETE": "deleted",
        "MODIFY": "modified",
        "RENAME": "renamed",
        "COPY": "copied",
    }
    return RawFileChange(
        path=str(getattr(modified, "new_path", "") or ""),
        old_path=getattr(modified, "old_path", None),
        change_type=mapping.get(name.upper(), "modified"),
        insertions=int(getattr(modified, "added_lines", 0) or 0),
        deletions=int(getattr(modified, "deleted_lines", 0) or 0),
        is_binary=bool(getattr(modified, "is_binary", False)),
    )


class PyDrillerGitSource:
    """``GitSource`` implementation backed by PyDriller."""

    def __init__(self, repo: str | Path) -> None:
        if Repository is None:
            raise GitSourceError(
                "PyDriller is not installed; install the 'reference' extra or use GitCliSource"
            )
        self.repo = Path(repo).resolve()
        if not self.repo.exists():
            raise GitSourceError(f"repository not found: {self.repo}")

    def commits(self, rev: str = "HEAD") -> list[RawCommit]:
        try:
            repository = Repository(str(self.repo), order="reverse")
            result: list[RawCommit] = []
            for commit in repository.traverse_commits():
                result.append(
                    RawCommit(
                        sha=commit.hash,
                        parents=tuple(commit.parents),
                        author_name=commit.author.name or "",
                        author_email=commit.author.email or "",
                        author_date=commit.author_date.isoformat(),
                        committer_date=commit.committer_date.isoformat(),
                        message=commit.msg or "",
                        files=tuple(_modification(item) for item in commit.modifications),
                        insertions=int(commit.insertions or 0),
                        deletions=int(commit.deletions or 0),
                    )
                )
            return result
        except Exception as exc:  # noqa: BLE001
            raise GitSourceError(f"PyDriller failed: {exc}") from exc

    def commit_count(self, rev: str = "HEAD") -> int:
        return len(self.commits(rev))
