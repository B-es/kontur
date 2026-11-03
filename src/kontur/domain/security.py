"""Pseudonym alias vault, bot filtering and quarantine helpers.

The alias vault is a prototype at-rest protection layer: the mapping is
encrypted with a keyed SHA-256 stream and authenticated with HMAC-SHA256.
It deliberately has no third-party dependency so the prototype remains
runnable in the minimal environment.  For production, replace it with
Fernet/KMS-backed encryption.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from .pseudonymize import email_digest, pseudonym_for_email

_BOT_RE = re.compile(
    r"(?:\[bot\]$|(?:^|[-_])bot(?:$|[-_])|dependabot|renovate|github-actions|gitlab-ci|ci-bot|automation)",
    re.IGNORECASE,
)


def is_bot(login: str = "", email: str = "") -> bool:
    return bool(_BOT_RE.search(login or "")) or bool(_BOT_RE.search(email or ""))


def _keystream(key: bytes, nonce: bytes, size: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < size:
        out.extend(hashlib.sha256(key + nonce + counter.to_bytes(8, "big")).digest())
        counter += 1
    return bytes(out[:size])


def _xor(data: bytes, stream: bytes) -> bytes:
    return bytes(a ^ b for a, b in zip(data, stream))


class AliasVault:
    """Encrypted mapping ``pseudonym -> email`` for one project."""

    def __init__(self, path: str | Path, *, key: bytes | None = None, salt: str = "") -> None:
        self.path = Path(path)
        self.salt = salt
        self._key = key or self._load_key()
        self._data: dict[str, str] = {}
        self._load()

    @property
    def access_log_path(self) -> Path:
        return self.path.with_suffix(self.path.suffix + ".access.log")

    def _audit(self, action: str, pseudonym: str) -> None:
        """Append an access record without the personal identifier itself (NFR-4)."""
        entry = {
            "at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "action": action,
            "pseudonym": pseudonym,
        }
        self.access_log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.access_log_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")

    def _load_key(self) -> bytes:
        env = os.environ.get("KONTUR_ALIAS_KEY", "")
        if env:
            return hashlib.sha256(env.encode("utf-8")).digest()
        key_path = self.path.with_suffix(".key")
        if key_path.exists():
            return bytes.fromhex(key_path.read_text(encoding="ascii").strip())
        key = secrets.token_bytes(32)
        key_path.parent.mkdir(parents=True, exist_ok=True)
        key_path.write_text(key.hex(), encoding="ascii")
        return key

    def _load(self) -> None:
        if not self.path.exists():
            return
        document = json.loads(self.path.read_text(encoding="utf-8"))
        nonce = bytes.fromhex(document["nonce"])
        ciphertext = bytes.fromhex(document["ciphertext"])
        tag = bytes.fromhex(document["tag"])
        expected = hmac.new(self._key, nonce + ciphertext, hashlib.sha256).digest()
        if not hmac.compare_digest(tag, expected):
            raise ValueError("alias vault authentication failed")
        plaintext = _xor(ciphertext, _keystream(self._key, nonce, len(ciphertext)))
        self._data = json.loads(plaintext.decode("utf-8"))

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        plaintext = json.dumps(self._data, ensure_ascii=False, sort_keys=True).encode("utf-8")
        nonce = secrets.token_bytes(16)
        ciphertext = _xor(plaintext, _keystream(self._key, nonce, len(plaintext)))
        tag = hmac.new(self._key, nonce + ciphertext, hashlib.sha256).digest()
        document = {
            "version": 1,
            "nonce": nonce.hex(),
            "ciphertext": ciphertext.hex(),
            "tag": tag.hex(),
        }
        self.path.write_text(json.dumps(document, sort_keys=True) + "\n", encoding="utf-8")

    def put(self, email: str) -> str:
        pseudonym = pseudonym_for_email(email, salt=self.salt)
        self._data[pseudonym] = email.strip().lower()
        self._save()
        self._audit("put", pseudonym)
        return pseudonym

    def resolve(self, pseudonym: str) -> str | None:
        value = self._data.get(pseudonym)
        if value is not None:
            self._audit("resolve", pseudonym)
        return value

    def forget(self, pseudonym: str) -> bool:
        if pseudonym not in self._data:
            return False
        del self._data[pseudonym]
        self._save()
        self._audit("forget", pseudonym)
        return True

    def digest(self, email: str) -> str:
        return email_digest(email, salt=self.salt)

    def __len__(self) -> int:
        return len(self._data)


def filter_bot_events(log, *, bot_logins: Iterable[str] = (), bot_emails: Iterable[str] = ()):
    """Return ``(filtered_log, removed_event_ids)`` without bot-authored events."""
    from ..domain.ocel import OcelLog

    logins = {item.casefold() for item in bot_logins}
    emails = {item.casefold() for item in bot_emails}
    filtered = OcelLog(object_types=log.object_types, event_types=log.event_types)
    for obj in log.sorted_objects():
        filtered.add_object(obj)
    for link in log.sorted_object_links():
        filtered.add_object_link(link)
    removed: list[str] = []
    for event in log.sorted_events():
        author = ""
        for link in event.links:
            if link.qualifier in {"author", "reviewer", "initiator"}:
                author = link.object_id
                break
        obj = log.objects.get(author)
        login = ""
        if obj is not None:
            for attr in obj.attributes:
                if attr.name in {"login", "pseudonym"}:
                    login = str(attr.value)
        if author in logins or author in emails or is_bot(login, author):
            removed.append(event.id)
            continue
        filtered.add_event(event)
    return filtered, tuple(removed)
