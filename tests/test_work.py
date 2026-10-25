import pytest

from kontur.domain.work import WorkSpec


def test_work_id_is_stable_and_prefixed() -> None:
    work = WorkSpec(key="w1", title="Test work")
    assert work.id.startswith("work_")
    assert work.id == WorkSpec(key="w1", title="Other title").id


def test_work_kind_validation() -> None:
    with pytest.raises(ValueError):
        WorkSpec(key="w1", title="Test", kind="unknown")


def test_work_key_and_title_are_required() -> None:
    with pytest.raises(ValueError):
        WorkSpec(key="", title="Test")
    with pytest.raises(ValueError):
        WorkSpec(key="w1", title="")


def test_work_deadline_is_optional() -> None:
    assert WorkSpec(key="w1", title="Test").deadline is None
    assert WorkSpec(key="w1", title="Test", deadline="2026-06-01").deadline == "2026-06-01"
