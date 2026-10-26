"""Сценарий ручной проверки контентного слоя.

Запуск из корня проекта:
    py -3.12 scripts\\manual_content_demo.py

Сценарий создаёт отдельный демо-проект в .build/manual-content и показывает:
1. индексацию двух Markdown-документов одной работы-папки;
2. семантическое изменение числа 0.80 -> 0.90;
3. подтверждение изменения человеком;
4. появление impact на «Курсовая/Введение.md» и проверку связи с источником;
5. запуск пяти агентов.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from kontur.content.agents.runtime import AgentRuntime
from kontur.content.service import ContentProject

DEMO_ROOT = ROOT / ".build" / "manual-content"


def main() -> int:
    if DEMO_ROOT.exists():
        shutil.rmtree(DEMO_ROOT)

    documents = DEMO_ROOT / "documents"
    work_dir = documents / "Курсовая"
    work_dir.mkdir(parents=True)

    (work_dir / "Введение.md").write_text(
        "# Введение\n\n"
        "Работа посвящена анализу процесса разработки учебных работ.\n\n"
        "Метод обеспечивает точность 0.80.\n",
        encoding="utf-8",
    )
    (work_dir / "Глава 1.md").write_text(
        "# Глава 1\n\n"
        "В этом разделе описан метод и его точность.\n\n"
        "Метод обеспечивает точность 0.80.\n",
        encoding="utf-8",
    )

    project = ContentProject(DEMO_ROOT, db_path=DEMO_ROOT / ".kontur" / "demo.sqlite")
    scan = project.scan()
    print("1. scan:")
    print(f"   indexed={scan.indexed}, updated={scan.updated}, unchanged={scan.unchanged}")
    print(f"   documents={[d.path for d in project.list_documents()]}")
    print(f"   roles={[(d.path, d.role) for d in project.list_documents()]}")

    result = project.save_document(
        "Курсовая/Глава 1.md",
        "# Глава 1\n\n"
        "В этом разделе описан метод и его точность.\n\n"
        "Метод обеспечивает точность 0.90.\n",
    )
    print("\n2. save_document:")
    print(f"   version={result.document.version}, created={result.created}, changes={len(result.changes)}")
    for change in result.changes:
        print(
            f"   id={change.id} type={change.change_type} severity={change.severity} "
            f"confidence={change.confidence} status={change.status}"
        )
        print(f"   summary={change.summary}")
        print(f"   heading={change.heading_path}")

    change = result.changes[0]
    confirmed, impacts = project.decide_change(change.id, "confirmed")
    print("\n3. confirm:")
    print(f"   change_id={confirmed.id}, status={confirmed.status}, impacts={len(impacts)}")
    for impact in impacts:
        print(
            f"   impact id={impact.id} source={impact.source_path} target={impact.target_path} "
            f"relation={impact.relation} priority={impact.priority} status={impact.status}"
        )
        print(f"   source_check={impact.source_message}")
        print(f"   reason={impact.reason}")
        print(f"   recommendation={impact.recommendation}")

    agent_result = AgentRuntime(project).run()
    print("\n4. agents:")
    print(f"   run_id={agent_result.run_id}, messages={len(agent_result.messages)}")
    for message in agent_result.messages:
        print(f"   [{message.agent}] {message.kind}: {message.message}")

    print("\n5. stats:", project.stats())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
