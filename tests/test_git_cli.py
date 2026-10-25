from pathlib import Path

import pytest

from kontur.adapters.git_cli import GitCliSource
from kontur.pipeline.extract import extract_repository
from kontur.domain.work import WorkSpec
from kontur.ports.git_source import GitSourceError
from tests.helpers import commit_file, git, init_repo


def test_commit_count_and_raw_commits(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo")
    commit_file(repo, "README.md", "# Test\n", "initial")
    commit_file(repo, "src/main.py", "print('hello')\n", "add main")

    source = GitCliSource(repo)
    assert source.commit_count() == 2
    commits = source.commits()
    assert [commit.message for commit in commits] == ["initial", "add main"]
    assert all(len(commit.sha) == 40 for commit in commits)
    assert commits[0].files[0].path == "README.md"
    assert commits[1].files[0].path == "src/main.py"
    assert commits[1].files[0].insertions > 0
    assert commits[1].insertions > 0


def test_rename_is_reported(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo")
    commit_file(repo, "old.txt", "content\n", "add old")
    git(repo, "mv", "old.txt", "new.txt")
    git(repo, "commit", "-m", "rename")

    commits = GitCliSource(repo).commits()
    renamed = commits[-1].files[0]
    assert renamed.path == "new.txt"
    assert renamed.old_path == "old.txt"
    assert renamed.change_type == "renamed"


def test_merge_commit_has_no_file_changes_and_warns(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo")
    commit_file(repo, "base.txt", "base\n", "base")
    main_branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    git(repo, "checkout", "-b", "feature")
    commit_file(repo, "feature.txt", "feature\n", "feature")
    git(repo, "checkout", main_branch)
    commit_file(repo, "main.txt", "main\n", "main")
    git(repo, "merge", "--no-ff", "-m", "merge feature", "feature")

    commits = GitCliSource(repo).commits()
    merge = next(commit for commit in commits if commit.is_merge)
    assert merge.files == ()

    result = extract_repository(
        repo,
        WorkSpec(key="w1", title="Merge test"),
    )
    assert result.completeness == 1.0
    assert any("merge" in warning for warning in result.warnings)


def test_not_a_repository_raises(tmp_path: Path) -> None:
    with pytest.raises(GitSourceError):
        GitCliSource(tmp_path)


def test_missing_git_executable_raises(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo")
    with pytest.raises(GitSourceError):
        GitCliSource(repo, git_executable="git-does-not-exist-kontur")
