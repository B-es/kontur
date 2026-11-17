"""Command-line interface for the Kontur prototype."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import __version__
from .adapters.platform_http import create_platform_source
from .adapters.sqlite_store import SqliteStore
from .content.export import export_project
from .domain.logging import configure_logging
from .domain.auth import AuthStore
from .adapters.pm4py_bridge import import_bpmn_pm4py
from .domain.bpmn import import_bpmn, import_pnml, write_pnml
from .domain.security import AliasVault
from .domain.normative import (
    NormativeModel,
    load_builtin_model,
    resolve_work_id,
)
from .domain.ocel import OcelLog
from .domain.work import WORK_KINDS, WorkSpec
from .pipeline.agents import participant_ids_for_work, run_agent_cycle
from .pipeline.backup import create_backup, verify_backup
from .pipeline.conformance import (
    ConformanceResult,
    conform_batch,
    conform_log,
    conform_work,
    write_conformance_csv,
)
from .pipeline.dataset import verify_dataset, write_dataset
from .pipeline.dictionaries import build_dictionaries, write_dictionaries
from .pipeline.extract import ExtractionResult, extract_repository
from .pipeline.journal import ExtractionJournal
from .pipeline.privacy import delete_participant, write_deletion_report
from .pipeline.quarantine import quarantine_unknown_events
from .pipeline.platform import augment_with_platform
from .pipeline.quality import build_quality_report, write_quality_report
from .pipeline.reports import (
    build_stream_summary,
    build_work_card,
    write_deviations_csv,
    write_experiment_protocol,
    write_stream_summary,
    write_work_cards_json,
    write_work_cards_markdown,
    write_work_cards_xlsx,
)
from .pipeline.trajectory import trajectory_log, write_trajectory_csv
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
    try:
        result = extract_repository(
            repo=repo,
            work=work,
            rev=args.rev,
            salt=args.salt,
            alias_vault=AliasVault(args.alias_vault) if args.alias_vault else None,
        )
    except Exception as exc:
        if args.journal:
            ExtractionJournal(args.journal).append(
                work=work.id, source=str(repo), stage="extract", error=str(exc)
            )
        raise
    if args.quarantine:
        quarantined = quarantine_unknown_events(result.log, path=args.quarantine)
        if quarantined.removed:
            result = ExtractionResult(
                log=quarantined.log,
                repo=result.repo,
                rev=result.rev,
                commits_in_git=result.commits_in_git,
                commits_extracted=result.commits_extracted,
                duration_seconds=result.duration_seconds,
                warnings=result.warnings
                + (f"quarantined unknown events: {len(quarantined.removed)}",),
            )
            print(f"quarantine:      {len(quarantined.removed)} event(s) -> {args.quarantine}")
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
        results = (
            conform_work(
                log,
                work_id,
                model,
                max_states=args.max_states,
                max_cost=args.max_cost,
            ),
        )
    else:
        results = conform_log(
            log,
            model,
            max_states=args.max_states,
            max_cost=args.max_cost,
        )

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

    log_file = args.log_file
    if log_file:
        candidate = Path(log_file)
        if not candidate.is_absolute():
            candidate = Path(args.root) / candidate
        log_file = str(candidate)
    configure_logging(args.log_level, json_logs=args.json_logs, log_file=log_file)
    app = create_app(args.root, content_dir=args.content_dir, db_path=args.db, local_mode=args.local)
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


def _cmd_extract_platform(args: argparse.Namespace) -> int:
    repo = Path(args.repo)
    work_key = args.work_id or repo.resolve().name
    work = WorkSpec(key=work_key, title=args.title or work_key, kind=args.kind, deadline=args.deadline)
    result = extract_repository(repo=repo, work=work, rev=args.rev, salt=args.salt)
    source = create_platform_source(
        args.platform,
        args.repo_slug,
        token=args.token or os.environ.get("KONTUR_PLATFORM_TOKEN", ""),
        base_url=args.base_url,
    )
    merge = augment_with_platform(result.log, work, source, salt=args.salt, since=args.since)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    result.log.write(out / "ocel.json")
    SqliteStore(out / "ocel.sqlite").write(result.log)
    write_quality_report(build_quality_report(result), out / "quality.json")
    print(f"work:            {work.id} ({work.kind})")
    print(f"commits:         {result.commits_extracted}/{result.commits_in_git}")
    print(f"platform:        {args.platform} {args.repo_slug}")
    print(f"added:           {merge.events_added}")
    print(f"skipped bots:    {merge.events_skipped_bots}")
    print(f"pr/review/issue: {merge.pull_requests}/{merge.reviews}/{merge.issues}")
    print(f"objects/events:  {len(result.log.objects)}/{len(result.log.events)}")
    print(f"out:             {out}")
    return 0


def _cmd_bpmn_import(args: argparse.Namespace) -> int:
    if args.from_pnml:
        model = import_pnml(args.bpmn, model_id=args.model_id)
    elif args.engine == "pm4py":
        model = import_bpmn_pm4py(args.bpmn, model_id=args.model_id)
    else:
        model = import_bpmn(args.bpmn, model_id=args.model_id)
    output = Path(args.out)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(model.to_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    if args.pnml:
        write_pnml(model, args.pnml)
    print(f"model:  {model.id}")
    print(f"places: {len(model.places)}  transitions: {len(model.transitions)}")
    print(f"out:    {output}")
    return 0


def _cmd_trajectory(args: argparse.Namespace) -> int:
    log = OcelLog.read(args.ocel)
    metrics = trajectory_log(log)
    for item in metrics:
        print(
            f"{item.work_id}: acts={item.act_count} I={item.intensity} "
            f"H={item.role_entropy} R={item.regularity}"
        )
    if args.out:
        write_trajectory_csv(metrics, args.out)
        print(f"out: {args.out}")
    return 0


def _cmd_agents(args: argparse.Namespace) -> int:
    log = OcelLog.read(args.ocel)
    model = NormativeModel.read(args.model) if args.model else load_builtin_model()
    store = SqliteStore(args.db) if args.db else None
    weekly_counts = None
    participant_weekly_counts = None
    if store is not None:
        since = (datetime.now(timezone.utc) - timedelta(days=7)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        weekly_counts = store.weekly_counts(since)
        participant_weekly_counts = {}
        for work_id, count in weekly_counts.items():
            for participant in participant_ids_for_work(log, work_id):
                participant_weekly_counts[participant] = participant_weekly_counts.get(participant, 0) + count
    report = run_agent_cycle(
        log,
        model,
        weekly_counts=weekly_counts,
        participant_weekly_counts=participant_weekly_counts,
    )
    for decision in report.decisions:
        print(
            f"{decision.work_id}: {decision.intervention} "
            f"utility={decision.utility:.3f} escalation={decision.escalation}"
        )
    if args.out:
        output = Path(args.out)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(report.to_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        print(f"out: {output}")
    if store is not None:
        store.record_interventions(
            [decision.to_dict() for decision in report.decisions], run_id=report.run_id
        )
    return 0


def _cmd_interventions(args: argparse.Namespace) -> int:
    rows = SqliteStore(args.db).list_interventions(work_id=args.work_id, limit=args.limit)
    print(json.dumps(rows, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _cmd_reaction(args: argparse.Namespace) -> int:
    ok = SqliteStore(args.db).record_reaction(args.id, args.reaction)
    if not ok:
        print(f"intervention not found: {args.id}", file=sys.stderr)
        return 1
    print(f"intervention {args.id}: {args.reaction}")
    return 0


def _cmd_dictionaries(args: argparse.Namespace) -> int:
    log = OcelLog.read(args.ocel)
    data = build_dictionaries(log, model_ids=tuple(args.model_id))
    write_dictionaries(data, args.out)
    print(f"works: {len(data['works'])}")
    print(f"students: {len(data['students'])}")
    print(f"checkpoints: {len(data['checkpoints'])}")
    print(f"out: {args.out}")
    return 0


def _cmd_delete_participant(args: argparse.Namespace) -> int:
    log = OcelLog.read(args.ocel)
    result = delete_participant(log, args.participant_id)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    result.log.write(args.out)
    if args.report:
        write_deletion_report(result, args.report)
    print(f"participant: {args.participant_id}")
    print(f"removed_events: {result.removed_events}")
    print(f"out: {args.out}")
    return 0


def _cmd_report(args: argparse.Namespace) -> int:
    log = OcelLog.read(args.ocel)
    model = NormativeModel.read(args.model) if args.model else load_builtin_model()
    results = conform_batch(
        log, model, max_states=args.max_states, max_cost=args.max_cost
    )
    metrics = {item.work_id: item for item in trajectory_log(log)}
    report = run_agent_cycle(log, model)
    decisions = {decision.work_id: decision for decision in report.decisions}
    history: dict[str, list[dict[str, object]]] = {}
    if args.db:
        store = SqliteStore(args.db)
        for item in store.list_interventions(limit=10_000):
            history.setdefault(str(item.get("work_id", "")), []).append(item)
    cards = [
        build_work_card(
            result.work_id,
            result,
            metrics.get(result.work_id),
            decisions.get(result.work_id),
            history=history.get(result.work_id, ()),
        )
        for result in results
    ]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    write_work_cards_json(cards, out / "work_cards.json")
    write_work_cards_markdown(cards, out / "work_cards.md")
    write_deviations_csv(results, out / "deviations.csv")
    write_work_cards_xlsx(cards, out / "work_cards.xlsx")
    summary = build_stream_summary(cards, results)
    write_stream_summary(summary, out / "stream_summary.json")
    write_experiment_protocol(
        out / "protocol.json",
        model_id=model.id,
        dataset_version=args.dataset_version,
        parameters={
            "max_states": args.max_states,
            "risk_threshold": summary.risk_threshold,
        },
        cards=cards,
        run_id=report.run_id,
    )
    print(f"works: {len(cards)}")
    print(f"risk:  {summary.risk_share:.3f}")
    print(f"out:   {out}")
    return 0


def _cmd_dataset(args: argparse.Namespace) -> int:
    if args.verify:
        print(json.dumps(verify_dataset(args.verify), ensure_ascii=False, indent=2))
        return 0
    log = OcelLog.read(args.ocel)
    manifest = write_dataset(log, args.out, dataset_id=args.id, source=args.source)
    print(f"dataset: {manifest.id}")
    print(f"events:  {manifest.event_count}")
    print(f"objects: {manifest.object_count}")
    print(f"sha256:  {manifest.ocel_sha256}")
    print(f"out:     {args.out}")
    return 0


def _cmd_user_add(args: argparse.Namespace) -> int:
    db = Path(args.db) if args.db else Path(args.root) / ".kontur" / "users.sqlite"
    store = AuthStore(db)
    try:
        user = store.add_user(args.login, args.password, role=args.role, display_name=args.name)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        store.close()
    print(f"user: {user.login} ({user.role})")
    print(f"db:   {db}")
    return 0


def _cmd_export_data(args: argparse.Namespace) -> int:
    result = export_project(args.root, args.out)
    print(f"archive: {result['archive']}")
    print(f"bytes:   {result['bytes']}")
    return 0


def _cmd_backup(args: argparse.Namespace) -> int:
    if args.verify:
        result = verify_backup(args.verify)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["ok"] else 1
    result = create_backup(args.root, args.out)
    print(f"backup: {result['backup']}")
    print(f"files:  {result['files']}")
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
    extract.add_argument("--alias-vault", default=None, help="optional encrypted alias vault path")
    extract.add_argument("--journal", default=None, help="optional extraction error journal (JSONL)")
    extract.add_argument("--quarantine", default=None, help="optional quarantine JSONL for unknown event types")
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
    conform.add_argument("--max-states", type=int, default=200_000)
    conform.add_argument("--max-cost", type=float, default=None)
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
    web.add_argument("--local", action="store_true", help="local mode: no auth, no supervision, self-confirm")
    web.add_argument(
        "--log-file",
        default=".kontur/logs/kontur.jsonl",
        help="JSONL application log (default: .kontur/logs/kontur.jsonl; use '' to disable)",
    )
    web.add_argument("--json-logs", action="store_true", help="write JSON logs to stderr too")
    web.add_argument("--log-level", default="INFO", help="log level (default: INFO)")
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

    extract_platform = subparsers.add_parser(
        "extract-platform",
        help="extract local Git commits and enrich them with platform API events",
    )
    extract_platform.add_argument("--repo", required=True, help="path to a local Git repository")
    extract_platform.add_argument("--platform", choices=("github", "gitlab", "gitea"), required=True)
    extract_platform.add_argument("--repo-slug", required=True, help="owner/repository or project path")
    extract_platform.add_argument("--out", required=True, help="output directory")
    extract_platform.add_argument("--work-id", default=None)
    extract_platform.add_argument("--title", default=None)
    extract_platform.add_argument("--kind", choices=WORK_KINDS, default="educational")
    extract_platform.add_argument("--deadline", default=None)
    extract_platform.add_argument("--rev", default="HEAD")
    extract_platform.add_argument("--salt", default=_default_salt())
    extract_platform.add_argument("--token", default="", help="API token (or KONTUR_PLATFORM_TOKEN)")
    extract_platform.add_argument("--base-url", default="", help="optional API base URL")
    extract_platform.add_argument("--since", default=None, help="ISO timestamp for incremental extraction")
    extract_platform.set_defaults(func=_cmd_extract_platform)

    bpmn_import = subparsers.add_parser("bpmn-import", help="convert a BPMN subset to a normative model")
    bpmn_import.add_argument("--bpmn", required=True, help="path to BPMN XML")
    bpmn_import.add_argument("--out", required=True, help="output model JSON")
    bpmn_import.add_argument("--model-id", default="bpmn-import")
    bpmn_import.add_argument("--pnml", default=None, help="optional PNML output")
    bpmn_import.add_argument("--from-pnml", action="store_true", help="import PNML instead of BPMN")
    bpmn_import.add_argument("--engine", choices=("native", "pm4py"), default="native", help="BPMN importer backend")
    bpmn_import.set_defaults(func=_cmd_bpmn_import)

    trajectory = subparsers.add_parser("trajectory", help="compute trajectory metrics for each work")
    trajectory.add_argument("--ocel", required=True)
    trajectory.add_argument("--out", default=None, help="optional CSV output")
    trajectory.set_defaults(func=_cmd_trajectory)

    agents = subparsers.add_parser("agents", help="run the seven-agent process cycle")
    agents.add_argument("--ocel", required=True)
    agents.add_argument("--model", default=None)
    agents.add_argument("--out", default=None, help="optional JSON report")
    agents.add_argument("--db", default=None, help="optional SQLite log/database for interventions")
    agents.set_defaults(func=_cmd_agents)

    report = subparsers.add_parser("report", help="build work cards, deviations and XLSX reports")
    report.add_argument("--ocel", required=True)
    report.add_argument("--model", default=None)
    report.add_argument("--out", required=True, help="output directory")
    report.add_argument("--dataset-version", default="")
    report.add_argument("--max-states", type=int, default=200_000)
    report.add_argument("--max-cost", type=float, default=None)
    report.add_argument("--db", default=None, help="optional intervention database for work-card history")
    report.set_defaults(func=_cmd_report)

    dataset = subparsers.add_parser("dataset", help="write or verify a versioned OCEL dataset")
    dataset.add_argument("--ocel", default=None)
    dataset.add_argument("--out", default=None)
    dataset.add_argument("--id", default=None)
    dataset.add_argument("--source", default="")
    dataset.add_argument("--verify", default=None, help="verify an existing dataset directory")
    dataset.set_defaults(func=_cmd_dataset)

    user_add = subparsers.add_parser("user-add", help="create a local web user")
    user_add.add_argument("--root", default=".", help="project root")
    user_add.add_argument("--db", default=None, help="users SQLite path")
    user_add.add_argument("--login", required=True)
    user_add.add_argument("--password", required=True)
    user_add.add_argument("--role", choices=("admin", "mentor", "author", "reviewer"), default="author")
    user_add.add_argument("--name", default="")
    user_add.set_defaults(func=_cmd_user_add)

    export_data = subparsers.add_parser(
        "export-data",
        help="export documents, content DB, logs and configuration as a ZIP",
    )
    export_data.add_argument("--root", default=".", help="project root")
    export_data.add_argument("--out", required=True, help="output ZIP path")
    export_data.set_defaults(func=_cmd_export_data)

    backup = subparsers.add_parser("backup", help="create or verify a project backup")
    backup.add_argument("--root", default=".", help="project root")
    backup.add_argument("--out", default=None, help="backup ZIP path")
    backup.add_argument("--verify", default=None, help="verify an existing backup ZIP")
    backup.set_defaults(func=_cmd_backup)

    dictionaries = subparsers.add_parser("dictionaries", help="export work/student/checkpoint dictionaries")
    dictionaries.add_argument("--ocel", required=True)
    dictionaries.add_argument("--model-id", action="append", default=[])
    dictionaries.add_argument("--out", required=True)
    dictionaries.set_defaults(func=_cmd_dictionaries)

    interventions = subparsers.add_parser("interventions", help="list recorded agent interventions")
    interventions.add_argument("--db", required=True)
    interventions.add_argument("--work-id", default=None)
    interventions.add_argument("--limit", type=int, default=200)
    interventions.set_defaults(func=_cmd_interventions)

    reaction = subparsers.add_parser("reaction", help="record a participant reaction to an intervention")
    reaction.add_argument("--db", required=True)
    reaction.add_argument("--id", type=int, required=True)
    reaction.add_argument("--reaction", choices=("opened", "replied", "ignored"), required=True)
    reaction.set_defaults(func=_cmd_reaction)

    delete_participant_parser = subparsers.add_parser(
        "delete-participant", help="remove a participant and keep anonymized aggregates"
    )
    delete_participant_parser.add_argument("--ocel", required=True)
    delete_participant_parser.add_argument("--participant-id", required=True)
    delete_participant_parser.add_argument("--out", required=True)
    delete_participant_parser.add_argument("--report", default=None)
    delete_participant_parser.set_defaults(func=_cmd_delete_participant)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
