from pathlib import Path

import pytest

from kontur.adapters.sqlite_store import SqliteStore
from tests.helpers import valid_log


def test_sqlite_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "ocel.sqlite"
    log = valid_log()
    store = SqliteStore(path)
    store.write(log)
    assert path.exists()
    restored = store.read()
    assert restored.to_dict() == log.to_dict()


def test_sqlite_preserves_attribute_types(tmp_path: Path) -> None:
    path = tmp_path / "ocel.sqlite"
    log = valid_log()
    SqliteStore(path).write(log)
    restored = SqliteStore(path).read()
    event = next(iter(restored.events.values()))
    values = {attr.name: attr.value for attr in event.attributes}
    assert values["insertions"] == 10
    assert values["is_merge"] is False
    assert values["sha"] == "a" * 40


def test_sqlite_overwrite_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "ocel.sqlite"
    log = valid_log()
    store = SqliteStore(path)
    store.write(log)
    store.write(log)
    assert store.read().to_dict() == log.to_dict()


def test_missing_store_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        SqliteStore(tmp_path / "missing.sqlite").read()
