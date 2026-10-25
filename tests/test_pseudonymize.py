from kontur.domain.pseudonymize import (
    email_digest,
    normalize_email,
    pseudonym_for_email,
    redact_text,
)


def test_normalize_email() -> None:
    assert normalize_email("  Student@Example.COM ") == "student@example.com"


def test_email_digest_depends_on_salt() -> None:
    assert email_digest("student@example.com") == email_digest("STUDENT@example.com")
    assert email_digest("student@example.com", salt="a") != email_digest(
        "student@example.com", salt="b"
    )


def test_pseudonym_has_no_email_and_is_stable() -> None:
    first = pseudonym_for_email("student@example.com", salt="test")
    second = pseudonym_for_email("STUDENT@example.com", salt="test")
    assert first == second
    assert first.startswith("student-")
    assert "@" not in first


def test_redact_text() -> None:
    text = "write to student@example.com or call +7 999 123-45-67"
    redacted = redact_text(text)
    assert "student@example.com" not in redacted
    assert "123-45-67" not in redacted
    assert "<email>" in redacted
    assert "<phone>" in redacted
