from pathlib import Path

import pytest

from kontur.domain.ids import stable_id
from kontur.domain.work import WorkSpec
from kontur.pipeline.extract import extract_repository
from kontur.pipeline.normalize import build_ocel, to_utc_iso
from kontur.ports.git_source import GitSource, RawCommit, RawFileChange
from tests.helpers import sample_commit


def test_to_utc_iso_converts_offset() -> None:
    assert to_utc_iso("2026-01-15T10:00:00+03:00") == "2026-01-15T07:00:00Z"
    assert to_utc_iso("2026-01-15T10:00:00") == "2026-01-15T10:00:00Z"


def test_build_ocel_creates_work_student_artifact_and_event() -> None:
    files = (
        RawFileChange("src/main.py", None, "added", insertions=10, deletions=0),
        RawFileChange("README.md", None, "added", insertions=3, deletions=0),
    )
    commit = sample_commit(files=files, message="add files")
    log = build_ocel([commit], WorkSpec(key="w1", title="Test work"), salt="test")

    assert len(log.objects) == 4  # work + student + 2 artifacts
    assert len(log.events) == 1
    work = next(obj for obj in log.sorted_objects() if obj.type == "work")
    student = next(obj for obj in log.sorted_objects() if obj.type == "student")
    artifacts = [obj for obj in log.sorted_objects() if obj.type == "artifact"]
    assert work.attributes and student.attributes
    assert {obj.id for obj in artifacts} == {
        stable_id("artifact", work.id, "src/main.py"),
        stable_id("artifact", work.id, "README.md"),
    }

    event = next(iter(log.events.values()))
    qualifiers = {link.qualifier for link in event.links}
    assert qualifiers == {"author", "relates_to_work", "changes"}
    assert event.time == "2026-01-15T07:05:00Z"
    values = {attr.name: attr.value for attr in event.attributes}
    assert values["sha"] == "a" * 40
    assert values["insertions"] == 10
    assert values["files_changed"] == 2


def test_build_ocel_deduplicates_students_and_artifacts() -> None:
    files = (RawFileChange("src/main.py", None, "modified", 1, 1),)
    commits = [
        sample_commit(sha="a" * 40, files=files),
        sample_commit(sha="b" * 40, files=files),
    ]
    log = build_ocel(commits, WorkSpec(key="w1", title="Test"), salt="test")
    assert len([obj for obj in log.objects.values() if obj.type == "student"]) == 1
    assert len([obj for obj in log.objects.values() if obj.type == "artifact"]) == 1


def test_build_ocel_rejects_duplicate_commit() -> None:
    commit = sample_commit()
    with pytest.raises(ValueError):
        build_ocel([commit, commit], WorkSpec(key="w1", title="Test"))


def test_build_ocel_empty_history_has_work_only() -> None:
    log = build_ocel([], WorkSpec(key="w1", title="Test"))
    assert len(log.objects) == 1
    assert next(iter(log.objects.values())).type == "work"
    assert len(log.events) == 0


def test_pseudonymization_removes_email_from_log() -> None:
    log = build_ocel(
        [sample_commit(message="contact student@example.com")],
        WorkSpec(key="w1", title="Test"),
        salt="test",
    )
    text = log.to_json()
    assert "student@example.com" not in text
    assert "@" not in text
    assert "<email>" in text


class FakeSource:
    def __init__(self, commits: list[RawCommit], count: int | None = None) -> None:
        self._commits = commits
        self._count = len(commits) if count is None else count

    def commits(self, rev: str = "HEAD") -> list[RawCommit]:
        return list(self._commits)

    def commit_count(self, rev: str = "HEAD") -> int:
        return self._count


def test_extract_repository_uses_source_and_reports_completeness(tmp_path: Path) -> None:
    source: GitSource = FakeSource([sample_commit()], count=2)
    result = extract_repository(
        tmp_path,
        WorkSpec(key="w1", title="Test"),
        source=source,
    )
    assert result.commits_in_git == 2
    assert result.commits_extracted == 1
    assert result.completeness == 0.5
    assert any("rev-list" in warning for warning in result.warnings)


def test_extract_repository_warns_about_merges(tmp_path: Path) -> None:
    merge = sample_commit(
        sha="b" * 40,
        parents=("a" * 40, "c" * 40),
        files=(),
    )
    source: GitSource = FakeSource([merge], count=1)
    result = extract_repository(tmp_path, WorkSpec(key="w1", title="Test"), source=source)
    assert result.completeness == 1.0
    assert any("merge" in warning for warning in result.warnings)
