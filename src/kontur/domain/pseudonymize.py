"""Pseudonymization and light redaction of free text.

The extraction pipeline must not persist raw e-mail addresses.  Names are not
needed for the prototype either: the student object is identified by a salted
digest, and the digest is the only author attribute that reaches the log.
"""

from __future__ import annotations

import re

from .ids import sha256_hex

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"(?<!\d)\+?\d[\d\-\s()]{8,}\d(?!\d)")


def normalize_email(email: str) -> str:
    return email.strip().lower()


def email_digest(email: str, salt: str = "") -> str:
    return sha256_hex(normalize_email(email), salt=salt)


def pseudonym_for_email(email: str, salt: str = "") -> str:
    return f"student-{email_digest(email, salt)[:10]}"


def redact_text(text: str) -> str:
    """Replace direct identifiers in free text with placeholders.

    This is intentionally conservative and lossy.  It is a guard against
    accidental leakage, not a substitute for a full DLP solution.
    """
    if not text:
        return ""
    text = EMAIL_RE.sub("<email>", text)
    text = PHONE_RE.sub("<phone>", text)
    return text
