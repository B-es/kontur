from __future__ import annotations

from pathlib import Path

from kontur.content.agents.runtime import AgentRuntime
from kontur.content.service import ContentProject


def _write(root: Path, name: str, content: str) -> None:
    path = root / "documents" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def test_agents_observe_empty_state(tmp_path: Path) -> None:
    _write(tmp_path, "intro.md", "# Введение\n\nКратко.\n")
    project = ContentProject(tmp_path)
    project.scan()

    result = AgentRuntime(project).run()
    names = {message.agent for message in result.messages}
    assert names == {"analyst", "impact", "adviser", "coordinator"}
    assert result.run_id.startswith("run_")
    assert "Подтверждённых семантических изменений пока нет" in result.summary
    assert len(project.store.list_agent_messages()) == len(result.messages)


def test_agents_use_confirmed_changes_and_open_impacts(tmp_path: Path) -> None:
    _write(tmp_path, "Курсовая/Введение.md", "# Введение\n\nКратко.\n")
    _write(tmp_path, "Курсовая/Глава.md", "# Глава\n\nТочность 0.80.\n")
    project = ContentProject(tmp_path)
    project.scan()
    change = project.save_document("Курсовая/Глава.md", "# Глава\n\nТочность 0.90.\n").changes[0]
    project.decide_change(change.id, "confirmed")

    result = AgentRuntime(project).run()
    names = {message.agent for message in result.messages}
    assert names == {"analyst", "impact", "adviser", "coordinator", "notifier"}
    assert "Открытые воздействия: 1" in result.summary
    assert "Курсовая/Введение.md" in result.summary
    assert "Черновик уведомления" in result.summary

    second = AgentRuntime(project).run()
    assert second.run_id != result.run_id
    assert len(project.store.list_agent_messages()) == len(result.messages) * 2
