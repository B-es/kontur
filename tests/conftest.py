"""Test configuration.

The DSH Windows sandbox denies directory enumeration for directories created
by subprocesses (including pytest's own tmp_path factory).  We therefore
disable pytest's tmpdir plugin and provide a minimal function-scoped
``tmp_path`` fixture that only creates a unique directory; it never lists or
cleans directories.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest


@pytest.fixture
def tmp_path() -> Path:
    base = Path(__file__).resolve().parent / "_tmp"
    base.mkdir(parents=True, exist_ok=True)
    path = base / uuid.uuid4().hex[:12]
    path.mkdir(parents=True, exist_ok=True)
    return path
