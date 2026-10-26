"""Run pytest under coverage.py and enforce the NFR-8 threshold."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run pytest and measure coverage.")
    parser.add_argument("--threshold", type=float, default=60.0)
    parser.add_argument("--out", default=str(ROOT / ".build" / "coverage.json"))
    parser.add_argument("pytest_args", nargs="*", default=["-q", "-p", "no:tmpdir"])
    args = parser.parse_args(argv)

    try:
        import coverage
        import pytest
    except ImportError as exc:  # pragma: no cover - environment guard
        print(f"missing dependency: {exc}. Install with: pip install -e .[dev]", file=sys.stderr)
        return 2

    cov = coverage.Coverage(source=["src/kontur"])
    cov.start()
    try:
        rc = pytest.main(args.pytest_args)
    finally:
        cov.stop()
        cov.save()
    percent = float(cov.report())
    payload = {
        "pytest_exit": int(rc),
        "percent": round(percent, 2),
        "threshold": args.threshold,
        "ok": int(rc) == 0 and percent >= args.threshold,
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"coverage: {percent:.2f}% threshold={args.threshold:.1f}%")
    print(f"pytest exit: {rc}")
    print(f"out: {out}")
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
