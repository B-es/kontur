"""Deterministic identifiers.

Every identifier in the log is derived from a stable natural key.  Re-running
extraction on an unchanged repository must therefore produce the same bytes.
The namespace is fixed for the project; changing it invalidates all ids.
"""

from __future__ import annotations

import hashlib
import uuid

_NAMESPACE = uuid.UUID("9f2c1e4a-6b7d-5e8f-9a0b-1c2d3e4f5a6b")


def stable_id(kind: str, *parts: str) -> str:
    """Return a stable, prefixed UUIDv5 for ``kind`` and ``parts``."""
    if not kind:
        raise ValueError("kind must not be empty")
    key = "\x1f".join((kind, *parts))
    return f"{kind}_{uuid.uuid5(_NAMESPACE, key).hex}"


def sha256_hex(value: str, salt: str = "") -> str:
    """SHA-256 of ``salt + value``, hex encoded."""
    return hashlib.sha256(f"{salt}\x1f{value}".encode("utf-8")).hexdigest()
