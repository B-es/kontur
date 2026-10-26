"""Local authentication and roles (S8).

Passwords are stored as PBKDF2-HMAC-SHA256 hashes.  Sessions are signed,
URL-safe tokens; the web layer stores one in an HttpOnly cookie.  This is a
small, dependency-free implementation suitable for a single-node prototype.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROLES = ("admin", "mentor", "author", "reviewer")
ROLE_LABELS = {
    "admin": "Администратор",
    "mentor": "Наставник",
    "author": "Автор",
    "reviewer": "Рецензент",
}


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class User:
    id: int
    login: str
    role: str
    display_name: str
    created_at: str

    @property
    def role_label(self) -> str:
        return ROLE_LABELS.get(self.role, self.role)


def hash_password(password: str, *, iterations: int = 200_000, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, iterations, salt_hex, digest_hex = encoded.split("$", 3)
    except ValueError:
        return False
    if algorithm != "pbkdf2_sha256":
        return False
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        bytes.fromhex(salt_hex),
        int(iterations),
    )
    return hmac.compare_digest(digest.hex(), digest_hex)


class AuthStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(str(self.path), check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                login TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL,
                display_name TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )
            """
        )
        self._connection.commit()

    def close(self) -> None:
        self._connection.close()

    def add_user(self, login: str, password: str, role: str = "author", display_name: str = "") -> User:
        if role not in ROLES:
            raise ValueError(f"unknown role: {role!r}")
        login = login.strip()
        if not login or not password:
            raise ValueError("login and password are required")
        try:
            cursor = self._connection.execute(
                "INSERT INTO users(login, password_hash, role, display_name, created_at) VALUES(?,?,?,?,?)",
                (login, hash_password(password), role, display_name, _now()),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"user already exists: {login}") from exc
        self._connection.commit()
        return self.get_user(int(cursor.lastrowid))  # type: ignore[arg-type]

    def get_user(self, user_id: int) -> User:
        row = self._connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None:
            raise KeyError(user_id)
        return _user(row)

    def find(self, login: str) -> User | None:
        row = self._connection.execute("SELECT * FROM users WHERE login = ?", (login.strip(),)).fetchone()
        return _user(row) if row else None

    def verify(self, login: str, password: str) -> User | None:
        row = self._connection.execute("SELECT * FROM users WHERE login = ?", (login.strip(),)).fetchone()
        if row is None or not verify_password(password, row["password_hash"]):
            return None
        return _user(row)

    def list_users(self) -> tuple[User, ...]:
        rows = self._connection.execute("SELECT * FROM users ORDER BY login").fetchall()
        return tuple(_user(row) for row in rows)

    def set_role(self, user_id: int, role: str) -> User:
        if role not in ROLES:
            raise ValueError(f"unknown role: {role!r}")
        self._connection.execute("UPDATE users SET role = ? WHERE id = ?", (role, user_id))
        self._connection.commit()
        return self.get_user(user_id)

    def delete_user(self, user_id: int) -> None:
        self._connection.execute("DELETE FROM users WHERE id = ?", (user_id,))
        self._connection.commit()


def _user(row: sqlite3.Row) -> User:
    return User(
        id=int(row["id"]),
        login=str(row["login"]),
        role=str(row["role"]),
        display_name=str(row["display_name"]),
        created_at=str(row["created_at"]),
    )


def _secret() -> bytes:
    value = os.environ.get("KONTUR_SECRET_KEY", "kontur-dev-secret")
    return value.encode("utf-8")


def sign_session(user: User, *, ttl_hours: int = 12) -> str:
    payload = {
        "sub": user.id,
        "login": user.login,
        "role": user.role,
        "exp": int((datetime.now(timezone.utc) + timedelta(hours=ttl_hours)).timestamp()),
    }
    body = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8")).decode("ascii")
    signature = hmac.new(_secret(), body.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{body}.{signature}"


def verify_session(token: str) -> dict[str, object] | None:
    try:
        body, signature = token.split(".", 1)
    except ValueError:
        return None
    expected = hmac.new(_secret(), body.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected):
        return None
    try:
        payload = json.loads(base64.urlsafe_b64decode(body.encode("ascii")))
    except Exception:
        return None
    if int(payload.get("exp", 0)) < int(datetime.now(timezone.utc).timestamp()):
        return None
    return payload
