"""NFR benchmark: normalize 10,000 synthetic commits and validate the OCEL log."""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kontur.domain.normative import load_builtin_model
from kontur.domain.work import WorkSpec
from kontur.pipeline.conformance import conform_batch
from kontur.pipeline.normalize import build_ocel
from kontur.pipeline.validate import validate_log
from kontur.ports.git_source import RawCommit, RawFileChange


def main() -> int:
    work = WorkSpec(key="bench", title="Benchmark work")
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    commits = []
    for index in range(10_000):
        stamp = (base + timedelta(minutes=index)).isoformat().replace("+00:00", "Z")
        commits.append(
            RawCommit(
                sha=f"{index:040x}",
                parents=(),
                author_name="Bench",
                author_email=f"student{index % 10}@example.com",
                author_date=stamp,
                committer_date=stamp,
                message=f"commit {index}",
                files=(RawFileChange(path=f"src/file{index % 50}.py", old_path=None, change_type="modified"),),
                insertions=1,
                deletions=1,
            )
        )
    started = time.perf_counter()
    log = build_ocel(commits, work, salt="bench")
    normalize_seconds = time.perf_counter() - started
    started = time.perf_counter()
    issues = validate_log(log)
    validate_seconds = time.perf_counter() - started
    model = load_builtin_model("normative_commit_only.json")
    started = time.perf_counter()
    works = 0
    for work_index in range(100):
        work = WorkSpec(key=f"bench-{work_index}", title=f"Benchmark {work_index}")
        work_commits = []
        for index in range(5):
            stamp = (base + timedelta(minutes=index)).isoformat().replace("+00:00", "Z")
            work_commits.append(
                RawCommit(
                    sha=f"{work_index:04x}{index:036x}",
                    parents=(),
                    author_name="Bench",
                    author_email=f"student{work_index % 10}@example.com",
                    author_date=stamp,
                    committer_date=stamp,
                    message=f"commit {index}",
                    files=(RawFileChange(path="chapter.md", old_path=None, change_type="modified"),),
                    insertions=1,
                    deletions=1,
                )
            )
        work_log = build_ocel(work_commits, work, salt="bench")
        results = conform_batch(work_log, model)
        works += len(results)
        if any(item.error for item in results):
            raise RuntimeError(f"conformance failed for {work.key}")
    works_seconds = time.perf_counter() - started
    payload = {
        "commits": len(commits),
        "events": len(log.events),
        "objects": len(log.objects),
        "normalize_seconds": round(normalize_seconds, 3),
        "validate_seconds": round(validate_seconds, 3),
        "works": works,
        "works_seconds": round(works_seconds, 3),
        "validation_errors": sum(1 for issue in issues if issue.severity == "error"),
        "within_5_minutes": normalize_seconds + validate_seconds <= 300,
        "within_10_minutes_100_works": works_seconds <= 600,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload["within_5_minutes"] and payload["within_10_minutes_100_works"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
