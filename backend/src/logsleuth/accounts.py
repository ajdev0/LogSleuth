"""User accounts, in their own SQLite file next to the log database.

A separate file, because DuckDB lets nobody else open the log database while an
ingest is writing to it, and that would block every login. SQLite comes with Python.
"""
from __future__ import annotations

import os
import re
import sqlite3
import threading
import unicodedata
import uuid
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

MIN_PASSWORD, MAX_PASSWORD = 15, 128
VERSION = 1  # raise it when the tables change, so an older LogSleuth refuses a newer file
SCHEMA = f"""
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    is_owner INTEGER NOT NULL DEFAULT 0 CHECK (is_owner IN (0, 1)),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
) STRICT;
-- The database itself allows only one owner, even if two commands run at once.
CREATE UNIQUE INDEX IF NOT EXISTS one_owner ON users (is_owner) WHERE is_owner = 1;
PRAGMA user_version = {VERSION};
COMMIT;
"""

_hasher = PasswordHasher()  # Argon2id, 64 MiB per password
_hashing = threading.Semaphore(2)  # so many logins at once can't use up the memory


class AccountError(Exception):
    """A problem to show to the person, such as a password that is too short."""


def default_path() -> Path:
    """LOGSLEUTH_ACCOUNTS_DB, or accounts.db in the folder of the log database."""
    if path := os.environ.get("LOGSLEUTH_ACCOUNTS_DB"):
        return Path(path)
    return Path(os.environ.get("LOGSLEUTH_DB", "logsleuth.duckdb")).with_name("accounts.db")


def connect(path: Path | None = None) -> sqlite3.Connection:
    """Open the accounts file, creating it if missing. Only this system user can read it."""
    path = path or default_path()
    # Created with these permissions from the start, so it is never readable by others.
    os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
    con = sqlite3.connect(path, timeout=10, autocommit=True)
    try:
        found = con.execute("PRAGMA user_version").fetchone()[0]
        if found > VERSION:
            raise AccountError(f"{path} was made by a newer version of LogSleuth.")
        if found < VERSION:
            con.executescript(SCHEMA)
    except BaseException:
        con.close()
        raise
    return con


def normalize_email(email: str) -> str:
    """One spelling per address, so Ali@x.com and ali@x.com are the same account."""
    email = unicodedata.normalize("NFKC", email).strip().lower()
    if len(email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        raise AccountError("That doesn't look like an email address.")
    return email


def _password_text(password: str) -> str:
    # The same letters can be typed as different code points on different keyboards.
    return unicodedata.normalize("NFKC", password)


def hash_password(password: str) -> str:
    """Check the length, then hash with Argon2id. The salt is random and kept in the hash."""
    password = _password_text(password)
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise AccountError(f"Use a password of {MIN_PASSWORD} to {MAX_PASSWORD} characters. "
                           "A few unrelated words work well.")
    with _hashing:
        return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    """Whether the password is right. A damaged hash counts as wrong."""
    password = _password_text(password)
    if len(password) > MAX_PASSWORD:
        return False
    try:
        with _hashing:
            return _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def has_owner(con: sqlite3.Connection) -> bool:
    return con.execute("SELECT 1 FROM users WHERE is_owner = 1").fetchone() is not None


def create_owner(con: sqlite3.Connection, email: str, password: str) -> str:
    """Create the one owner account. Returns the normalized email."""
    email = normalize_email(email)
    password_hash = hash_password(password)
    try:
        con.execute("INSERT INTO users (user_id, email, password_hash, is_owner) "
                    "VALUES (?, ?, ?, 1)", [uuid.uuid4().hex, email, password_hash])
    except sqlite3.IntegrityError as e:
        raise AccountError("There is already an owner, or an account with this email.") from e
    return email
