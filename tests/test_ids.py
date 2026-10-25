from kontur.domain.ids import sha256_hex, stable_id


def test_stable_id_is_deterministic() -> None:
    assert stable_id("event", "commit", "w1", "a" * 40) == stable_id(
        "event", "commit", "w1", "a" * 40
    )


def test_stable_id_is_prefixed_and_part_sensitive() -> None:
    first = stable_id("work", "w1")
    second = stable_id("work", "w2")
    assert first.startswith("work_")
    assert first != second
    assert stable_id("student", "w1") != first


def test_stable_id_rejects_empty_kind() -> None:
    try:
        stable_id("", "x")
    except ValueError:
        return
    raise AssertionError("empty kind must be rejected")


def test_sha256_hex_is_salted() -> None:
    plain = sha256_hex("student@example.com")
    salted = sha256_hex("student@example.com", salt="test")
    assert plain != salted
    assert len(plain) == 64
