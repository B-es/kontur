"""Command-line interface for the Kontur prototype."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path

from . import __version__
from .adapters.sqlite_store import SqliteStore
from .domain.normative import (
    NormativeModel,
    load_builtin_model,
    resolve_work_id,
)
from .domain.ocel import OcelLog
from .domain.work import WORK_KINDS, WorkSpec
from .pipeline.conformance import (
    ConformanceResult,
    conform_log,
    conform_work,
)
from .pipeline.extract import extract_repository
from .pipeline.quality import build_quality_report, write_quality_report
from .pipeline.validate import has_errors, validate_log
from .pipeline.xes import export_xes


def _default_salt() -> str:
    return os.environ.get("KONTUR_SALT", "kontur-dev")


def _cmd_extract(args: argparse.Namespace) -> int:
    repo = Path(args.repo)
    work_id = args.work_id or repo.resolve().name
    title = args.title or work_id
    work = WorkSpec(
        key=work_id,
        title=title,
        kind=args.kind,
        deadline=args.deadline,
    )
    result = extract_repository(
        repo=repo,
        work=work,
        rev=args.rev,
        salt=args.salt,
    )
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    ocel_path = out / "ocel.json"
    db_path = out / "ocel.sqlite"
    quality_path = out / "quality.json"
    xes_path = out / "ocel.xes"

    result.log.write(ocel_path)
    SqliteStore(db_path).write(result.log)
    write_quality_report(build_quality_report(result), quality_path)
    export_xes(result.log, xes_path)

    issues = validate_log(result.log)
    errors = [issue for issue in issues if issue.severity == "error"]
    warnings = [issue for issue in issues if issue.severity == "warning"]

    print(f"work:            {work.id} ({work.kind})")
    print(f"repo:            {result.repo}")
    print(f"rev:             {result.rev}")
    print(f"commits:         {result.commits_extracted}/{result.commits_in_git}")
    print(f"completeness:    {result.completeness:.4f}")
    print(f"objects/events:  {len(result.log.objects)}/{len(result.log.events)}")
    print(f"duration:        {result.duration_seconds:.3f}s")
    print(f"ocel:            {ocel_path}")
    print(f"sqlite:          {db_path}")
    print(f"xes:             {xes_path}")
    print(f"quality:         {quality_path}")
    if warnings:
        print(f"validation:      {len(warnings)} warning(s)")
        for issue in warnings:
            print(f"  {issue}")
    if errors:
        print(f"validation:      {len(errors)} error(s)")
        for issue in errors:
            print(f"  {issue}")
        return 1
    print("validation:      ok")
    return 0


def _cmd_validate(args: argparse.Namespace) -> int:
    log = OcelLog.read(args.ocel)
    issues = validate_log(log)
    if not issues:
        print("validation: ok")
        return 0
    for issue in issues:
        print(issue)
    errors = sum(1 for issue in issues if issue.severity == "error")
    warnings = sum(1 for issue in issues if issue.severity == "warning")
    print(f"summary: {errors} error(s), {warnings} warning(s)")
    return 1 if has_errors(issues) else 0


def _cmd_export(args: argparse.Namespace) -> int:
    log = SqliteStore(args.db).read()
    if args.format == "json":
        log.write(args.out)
    elif args.format == "xes":
        export_xes(log, args.out)
    else:  # pragma: no cover - argparse restricts the choices
        raise ValueError(f"unsupported export format: {args.format}")
    print(f"exported {args.format}: {args.out}")
    return 0


def _cmd_info(args: argparse.Namespace) -> int:
    log = OcelLog.read(args.ocel)
    objects = Counter(obj.type for obj in log.objects.values())
    events = Counter(event.type for event in log.events.values())
    times = sorted(event.time for event in log.events.values())
    print(f"objects: {len(log.objects)}")
    for name, count in sorted(objects.items()):
        print(f"  {name}: {count}")
    print(f"events: {len(log.events)}")
    for name, count in sorted(events.items()):
        print(f"  {name}: {count}")
    if times:
        print(f"time range: {times[0]} .. {times[-1]}")
    return 0


def _print_conformance(result: ConformanceResult) -> None:
    print(f"work:            {result.work_id}")
    print(f"model:           {result.model_id}")
    print(f"trace:           {result.trace_length} event(s)")
    print(f"fitness:         {result.fitness:.4f}")
    print(f"cost:            {result.cost:.2f} / {result.c0:.2f}")
    print(f"deviations:      {len(result.deviations)}")
    for step in result.deviations:
        if step.kind == "log":
            subject = f"event {step.event_id} ({step.event_type})"
        else:
            subject = f"transition {step.transition_id} ({step.transition_label or 'tau'})"
        print(
            f"  {step.kind:5s} {subject} "
            f"class={step.violation_class} cost={step.cost:.2f}"
        )


def _cmd_conform(args: argparse.Namespace) -> int:
    log = OcelLog.read(args.ocel)
    model = (
        NormativeModel.read(args.model)
        if args.model
        else load_builtin_model()
    )
    if args.work_id:
        work_id = resolve_work_id(log, args.work_id)
        results = (conform_work(log, work_id, model),)
    else:
        results = conform_log(log, model)

    for result in results:
        _print_conformance(result)

    if args.out:
        payload = {
            "model": model.id,
            "results": [result.to_dict() for result in results],
        }
        output_path = Path(args.out)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with output_path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(
                json.dumps(
                    payload,
                    ensure_ascii=False,
                    sort_keys=True,
                    indent=2,
                )
                + "\n"
            )
    return 0


def _cmd_web(args: argparse.Namespace) -> int:
    try:
        import uvicorn
    except ImportError as exc:  # pragma: no cover - web extra is optional
        raise SystemExit(
            "web dependencies are missing; install them with "
            "`py -3.12 -m pip install fastapi uvicorn jinja2 markdown-it-py python-multipart`"
        ) from exc
    from .web.app import create_app

    app = create_app(args.root, content_dir=args.content_dir, db_path=args.db)
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


def _cmd_content_scan(args: argparse.Namespace) -> int:
    from .content.service import ContentProject

    project = ContentProject(args.root, content_dir=args.content_dir, db_path=args.db)
    result = project.scan()
    print(f"indexed:   {result.indexed}")
    print(f"updated:   {result.updated}")
    print(f"unchanged: {result.unchanged}")
    print(f"changes:   {len(result.changes)}")
    for change in result.changes:
        print(f"  #{change.id} {change.doc_path} [{change.change_type}] {change.summary}")
    return 0


def _cmd_content_graph(args: argparse.Namespace) -> int:
    from .content.service import ContentProject

    project = ContentProject(args.root, content_dir=args.content_dir, db_path=args.db)
    graph = project.document_graph(args.path)
    if graph is None:
        print(f"document not found: {args.path}", file=sys.stderr)
        return 2
    payload = graph.to_dict()
    if args.out:
        output_path = Path(args.out)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"graph: {args.path}")
        print(f"nodes: {payload['stats']['nodes']}  edges: {payload['stats']['edges']}")
        print(f"out:   {output_path}")
    else:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kontur",
        description="Object-centric fixation of the development history of works",
    )
    parser.add_argument("--version", action="version", version=f"kontur {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    extract = subparsers.add_parser("extract", help="extract a Git repository into OCEL")
    extract.add_argument("--repo", required=True, help="path to a Git repository")
    extract.add_argument("--out", required=True, help="output directory")
    extract.add_argument("--work-id", default=None, help="stable work key (default: repo name)")
    extract.add_argument("--title", default=None, help="work title")
    extract.add_argument(
        "--kind",
        choices=WORK_KINDS,
        default="educational",
        help="work kind (default: educational)",
    )
    extract.add_argument("--deadline", default=None, help="optional deadline (ISO date)")
    extract.add_argument("--rev", default="HEAD", help="Git revision or range (default: HEAD)")
    extract.add_argument("--salt", default=_default_salt(), help="pseudonymization salt")
    extract.set_defaults(func=_cmd_extract)

    validate = subparsers.add_parser("validate", help="validate an OCEL JSON file")
    validate.add_argument("--ocel", required=True, help="path to ocel.json")
    validate.set_defaults(func=_cmd_validate)

    export = subparsers.add_parser("export", help="export from SQLite to JSON or XES")
    export.add_argument("--db", required=True, help="path to ocel.sqlite")
    export.add_argument("--out", required=True, help="output file")
    export.add_argument("--format", choices=("json", "xes"), default="json")
    export.set_defaults(func=_cmd_export)

    info = subparsers.add_parser("info", help="summarize an OCEL JSON file")
    info.add_argument("--ocel", required=True, help="path to ocel.json")
    info.set_defaults(func=_cmd_info)

    conform = subparsers.add_parser(
        "conform",
        help="align work traces against a normative OCPN model",
    )
    conform.add_argument("--ocel", required=True, help="path to ocel.json")
    conform.add_argument(
        "--model",
        default=None,
        help="path to a normative model JSON (default: built-in development model)",
    )
    conform.add_argument(
        "--work-id",
        default=None,
        help="work object id or stable key (default: all works)",
    )
    conform.add_argument(
        "--out",
        default=None,
        help="optional path for a JSON conformance report",
    )
    conform.set_defaults(func=_cmd_conform)

    web = subparsers.add_parser(
        "web",
        help="start the Markdown content web interface",
    )
    web.add_argument("--root", default=".", help="project root")
    web.add_argument(
        "--content-dir",
        default=None,
        help="subdirectory for Markdown documents (default: documents or config)",
    )
    web.add_argument("--host", default="127.0.0.1", help="bind host")
    web.add_argument("--port", type=int, default=8000, help="bind port")
    web.add_argument("--db", default=None, help="optional content SQLite path")
    web.set_defaults(func=_cmd_web)

    content_scan = subparsers.add_parser(
        "content-scan",
        help="index Markdown files and create semantic change candidates",
    )
    content_scan.add_argument("--root", default=".", help="project root")
    content_scan.add_argument(
        "--content-dir",
        default=None,
        help="subdirectory for Markdown documents (default: documents or config)",
    )
    content_scan.add_argument("--db", default=None, help="optional content SQLite path")
    content_scan.set_defaults(func=_cmd_content_scan)

    content_graph = subparsers.add_parser(
        "content-graph",
        help="print or export the entity/relationship graph of one document",
    )
    content_graph.add_argument("--root", default=".", help="project root")
    content_graph.add_argument(
        "--content-dir",
        default=None,
        help="subdirectory for Markdown documents (default: documents or config)",
    )
    content_graph.add_argument("--db", default=None, help="optional content SQLite path")
    content_graph.add_argument("--path", required=True, help="document path inside the content directory")
    content_graph.add_argument("--out", default=None, help="optional JSON output path")
    content_graph.set_defaults(func=_cmd_content_graph)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
