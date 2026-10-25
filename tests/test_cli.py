from pathlib import Path

import pytest

from kontur.cli import main
from kontur.domain.ocel import OcelLog
from kontur.ports.git_source import GitSourceError
from tests.helpers import commit_file, init_repo


def _repo(tmp_path: Path) -> Path:
    repo = init_repo(tmp_path / "repo")
    commit_file(repo, "README.md", "# Test\n", "initial")
    commit_file(repo, "src/main.py", "print('hello')\n", "add main")
    return repo


def test_extract_validate_info_and_export(tmp_path: Path, capsys) -> None:
    repo = _repo(tmp_path)
    out = tmp_path / "out"
    assert (
        main(
            [
                "extract",
                "--repo",
                str(repo),
                "--out",
                str(out),
                "--work-id",
                "w1",
                "--title",
                "Test work",
                "--kind",
                "educational",
                "--salt",
                "test",
            ]
        )
        == 0
    )
    assert (out / "ocel.json").exists()
    assert (out / "ocel.sqlite").exists()
    assert (out / "ocel.xes").exists()
    assert (out / "quality.json").exists()

    log = OcelLog.read(out / "ocel.json")
    assert len(log.events) == 2
    assert len([obj for obj in log.objects.values() if obj.type == "student"]) == 1
    assert len([obj for obj in log.objects.values() if obj.type == "artifact"]) == 2

    assert main(["validate", "--ocel", str(out / "ocel.json")]) == 0
    assert main(["info", "--ocel", str(out / "ocel.json")]) == 0
    info = capsys.readouterr().out
    assert "objects: 4" in info
    assert "events: 2" in info

    exported = tmp_path / "exported.json"
    assert (
        main(
            [
                "export",
                "--db",
                str(out / "ocel.sqlite"),
                "--out",
                str(exported),
                "--format",
                "json",
            ]
        )
        == 0
    )
    assert OcelLog.read(exported).to_dict() == log.to_dict()

    exported_xes = tmp_path / "exported.xes"
    assert (
        main(
            [
                "export",
                "--db",
                str(out / "ocel.sqlite"),
                "--out",
                str(exported_xes),
                "--format",
                "xes",
            ]
        )
        == 0
    )
    assert "<trace>" in exported_xes.read_text(encoding="utf-8")


def test_extract_is_byte_identical_across_runs(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    first = tmp_path / "first"
    second = tmp_path / "second"
    base = ["extract", "--repo", str(repo), "--salt", "test", "--work-id", "w1"]
    assert main([*base, "--out", str(first)]) == 0
    assert main([*base, "--out", str(second)]) == 0
    assert (first / "ocel.json").read_bytes() == (second / "ocel.json").read_bytes()
    assert (first / "ocel.xes").read_bytes() == (second / "ocel.xes").read_bytes()


def test_extract_then_conform(tmp_path: Path, capsys) -> None:
    repo = _repo(tmp_path)
    out = tmp_path / "out"
    assert main(["extract", "--repo", str(repo), "--out", str(out), "--work-id", "w1"]) == 0

    commit_only = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "kontur"
        / "data"
        / "normative_commit_only.json"
    )
    assert (
        main(
            [
                "conform",
                "--ocel",
                str(out / "ocel.json"),
                "--model",
                str(commit_only),
            ]
        )
        == 0
    )
    assert "fitness:         1.0000" in capsys.readouterr().out

    # The full model has no review/merge events in a Git-only log, so it must
    # report deviations rather than fail.
    assert main(["conform", "--ocel", str(out / "ocel.json")]) == 0
    full_output = capsys.readouterr().out
    assert "deviations:" in full_output
    assert "fitness:" in full_output


def test_extract_missing_repository_fails(tmp_path: Path) -> None:
    with pytest.raises(GitSourceError):
        main(
            [
                "extract",
                "--repo",
                str(tmp_path / "missing"),
                "--out",
                str(tmp_path / "out"),
            ]
        )
