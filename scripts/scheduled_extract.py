"""Scheduled extraction loop (FR-1.5).

Example:
    py -3.12 scripts/scheduled_extract.py --repo C:\\repo --out out --work-id demo --interval 3600
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kontur.domain.work import WorkSpec  # noqa: E402
from kontur.pipeline.extract import extract_repository  # noqa: E402
from kontur.pipeline.journal import ExtractionJournal  # noqa: E402


def run_once(args: argparse.Namespace) -> int:
    work = WorkSpec(key=args.work_id, title=args.title, kind=args.kind)
    journal = ExtractionJournal(args.journal) if args.journal else None
    try:
        result = extract_repository(
            args.repo,
            work,
            rev=args.rev,
            salt=args.salt,
            alias_vault=None,
        )
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        result.log.write(out / "ocel.json")
        if journal:
            journal.append(args.work_id, args.repo, "extract", "")
        print(f"commits: {result.commits_extracted}/{result.commits_in_git}")
        print(f"completeness: {result.completeness:.4f}")
        return 0
    except Exception as exc:  # noqa: BLE001 - journal must capture any extraction failure
        if journal:
            journal.append(args.work_id, args.repo, "extract", repr(exc))
        print(f"extraction failed: {exc}", file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Repeated Git extraction with error journal")
    parser.add_argument("--repo", required=True)
    parser.add_argument("--out", required=True, help="output directory for ocel.json")
    parser.add_argument("--work-id", required=True)
    parser.add_argument("--title", default="")
    parser.add_argument("--kind", choices=("educational", "research"), default="educational")
    parser.add_argument("--rev", default="HEAD")
    parser.add_argument("--salt", default="kontur-dev")
    parser.add_argument("--journal", default=".kontur/extraction-journal.jsonl")
    parser.add_argument("--interval", type=int, default=3600, help="seconds between runs")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args(argv)

    if args.once:
        return run_once(args)
    while True:
        code = run_once(args)
        if code != 0:
            print("next attempt after interval", file=sys.stderr)
        time.sleep(max(60, args.interval))


if __name__ == "__main__":
    raise SystemExit(main())
