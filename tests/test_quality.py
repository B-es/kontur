import json
from pathlib import Path

from kontur.pipeline.extract import ExtractionResult
from kontur.pipeline.quality import build_quality_report, write_quality_report
from tests.helpers import valid_log


def _result() -> ExtractionResult:
    return ExtractionResult(
        log=valid_log(),
        repo=Path("repo"),
        rev="HEAD",
        commits_in_git=2,
        commits_extracted=1,
        duration_seconds=0.125,
        warnings=("one warning",),
    )


def test_quality_report_counts() -> None:
    report = build_quality_report(_result())
    assert report["commits_in_git"] == 2
    assert report["commits_extracted"] == 1
    assert report["completeness"] == 0.5
    assert report["objects"] == 3
    assert report["events"] == 1
    assert report["authors"] == 1
    assert report["artifacts"] == 1
    assert report["objects_by_type"] == {"artifact": 1, "student": 1, "work": 1}
    assert report["events_by_type"] == {"commit": 1}
    assert report["warnings"] == ["one warning"]


def test_quality_report_is_written_as_json(tmp_path: Path) -> None:
    path = tmp_path / "quality.json"
    write_quality_report(build_quality_report(_result()), path)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1
    assert data["duration_seconds"] == 0.125
    assert path.read_text(encoding="utf-8").endswith("\n")
