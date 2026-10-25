from pathlib import Path

from kontur.domain.ids import stable_id
from kontur.domain.ocel import Attribute, EventObjectLink, OcelEvent, OcelObject
from kontur.pipeline.normalize import build_ocel
from kontur.pipeline.xes import export_xes
from kontur.domain.work import WorkSpec
from tests.helpers import sample_commit, valid_log


def test_export_contains_trace_event_and_projection_attributes(tmp_path: Path) -> None:
    path = tmp_path / "ocel.xes"
    export_xes(valid_log(), path)
    text = path.read_text(encoding="utf-8")
    assert '<?xml version="1.0" encoding="UTF-8"?>' in text
    assert '<log xes.version="2.0"' in text
    assert text.count("<trace>") == 1
    assert text.count("<event>") == 1
    assert 'key="concept:name" value="commit"' in text
    assert 'key="time:timestamp"' in text
    assert 'key="org:resource"' in text
    assert 'key="artifact:path" value="src/main.py"' in text
    assert 'key="work.title" value="Test work"' in text


def test_export_escapes_attribute_values(tmp_path: Path) -> None:
    log = build_ocel(
        [sample_commit(message='<tag> & "quote"')],
        WorkSpec(key="w1", title="Test"),
        salt="test",
    )
    path = tmp_path / "ocel.xes"
    export_xes(log, path)
    text = path.read_text(encoding="utf-8")
    assert "&lt;tag&gt;" in text
    assert "&amp;" in text
    assert "&quot;quote&quot;" in text
    assert "<tag>" not in text


def test_export_writes_one_trace_per_work(tmp_path: Path) -> None:
    log = valid_log()
    first_work = next(obj for obj in log.objects.values() if obj.type == "work")
    second_work = OcelObject(
        stable_id("work", "w2"),
        "work",
        (Attribute("kind", "research"), Attribute("title", "Second work")),
    )
    log.add_object(second_work)
    student = next(obj for obj in log.objects.values() if obj.type == "student")
    log.add_event(
        OcelEvent(
            stable_id("event", "commit", second_work.id, "b" * 40),
            "commit",
            "2026-01-16T07:00:00Z",
            (Attribute("sha", "b" * 40),),
            (
                EventObjectLink(student.id, "author"),
                EventObjectLink(second_work.id, "relates_to_work"),
            ),
        )
    )
    path = tmp_path / "ocel.xes"
    export_xes(log, path)
    text = path.read_text(encoding="utf-8")
    assert text.count("<trace>") == 2
    assert first_work.id in text
    assert second_work.id in text


def test_export_is_deterministic(tmp_path: Path) -> None:
    first = tmp_path / "first.xes"
    second = tmp_path / "second.xes"
    export_xes(valid_log(), first)
    export_xes(valid_log(), second)
    assert first.read_bytes() == second.read_bytes()
