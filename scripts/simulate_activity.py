#!/usr/bin/env python3
"""Generate synthetic content-layer activity for demos and tests.

The script uses the same ContentProject API as the web UI: it creates works,
saves versions, adds supervisors and comments, confirms/rejects changes and
adds sources. It does not emulate Git commits; those remain in the process
layer.

Generation is fully deterministic: the result depends only on --works and
--cycles, no random generator is involved, so no seed is accepted.

Run from the repository root:
    py -3.12 scripts/simulate_activity.py --root . --works 2 --cycles 3
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _load_project(root: Path):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from kontur.content.service import ContentProject

    return ContentProject(root)


def main() -> int:
    parser = argparse.ArgumentParser(description="Synthetic activity generator")
    parser.add_argument("--root", default=".", help="project root")
    parser.add_argument("--works", type=int, default=2, help="number of works")
    parser.add_argument("--cycles", type=int, default=3, help="editing cycles per work")
    parser.add_argument("--report", default=".kontur/synthetic-report.json")
    args = parser.parse_args()

    root = Path(args.root).resolve()
    project = _load_project(root)
    project.scan()

    author = {"sub": 1001, "login": "student", "role": "author"}
    mentor = {"sub": 2001, "login": "mentor", "role": "mentor"}
    report: list[dict[str, object]] = []

    for index in range(max(1, args.works)):
        kind = "group" if index % 2 == 0 else "monolith"
        work = project.create_work(f"Синтетическая работа {index + 1}", kind, actor=author)
        paths: list[str] = []
        if kind == "group":
            intro = f"{work.key}/Введение.md"
            chapter = f"{work.key}/Глава 1.md"
            project.save_document(
                chapter,
                "# Глава 1\n\nВ этой главе описан метод и результат 0.80.\n",
                actor=author,
            )
            paths = [intro, chapter]
        else:
            paths = [work.key]

        project.add_supervisor(
            work.key,
            int(mentor["sub"]),
            str(mentor["login"]),
            permissions=("comment", "edit"),
            actor=author,
        )
        mode = "approval" if index == 0 else "advisory"
        project.set_supervision_mode(work.key, mode, actor=mentor)

        for cycle in range(max(1, args.cycles)):
            path = paths[cycle % len(paths)]
            document = project.get_document(path)
            if document is None:
                continue
            paragraph = (
                f"Цикл {cycle + 1}: уточнение формулировки, результат "
                f"{0.80 + (cycle + 1) * 0.01:.2f}."
            )
            result = project.save_document(
                path,
                document.content.rstrip() + "\n\n" + paragraph + "\n",
                actor=author,
            )
            project.add_version_comment(
                path,
                result.document.version,
                "Проверьте согласованность с введением.",
                actor=mentor,
                anchor=paragraph[:40],
            )
            approver = mentor if mode == "approval" else author
            for change in result.changes[:2]:
                project.decide_change(change.id, "confirmed", actor=approver)

        project.add_source(
            work.key,
            1,
            f"Источник для работы {index + 1}",
            authors="Иванов И. И.",
            year="2025",
            url=f"https://example.org/source-{index + 1}",
            note="Синтетический источник",
        )
        report.append(
            {
                "work": work.key,
                "kind": work.kind,
                "mode": mode,
                "documents": list(work.documents),
                "versions": sum(len(project.document_versions(path)) for path in paths),
                "comments": sum(len(project.version_comments(path)) for path in paths),
            }
        )

    payload = {
        "generated": project.stats(),
        "collaboration": project.collaboration_stats(),
        "works": report,
    }
    out = root / args.report
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
