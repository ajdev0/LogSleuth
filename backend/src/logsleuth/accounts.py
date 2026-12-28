"""User accounts, in their own SQLite file next to the log database.

A separate file, because DuckDB lets nobody else open the log database while an
ingest is writing to it, and that would block every login. SQLite comes with Python.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import threading
import time
import unicodedata
import uuid
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

MIN_PASSWORD, MAX_PASSWORD = 15, 128
SESSION_SECONDS = 7 * 24 * 3600  # a login lasts at most this long
IDLE_SECONDS = 12 * 3600  # and ends sooner if it isn't used
VERSION = 2  # raise it when the tables change, so an older LogSleuth refuses a newer file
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
-- Only a hash of the token: a copy of this file can't be used to sign in.
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users ON DELETE CASCADE,
    created_at INTEGER NOT NULL,
    used_at INTEGER NOT NULL
) STRICT;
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
        con.execute("PRAGMA foreign_keys = ON")  # deleting a user ends their sessions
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


@dataclass(frozen=True)
class User:
    user_id: str
    email: str
    is_owner: bool


@cache
def _dummy_hash() -> str:
    return _hasher.hash(secrets.token_urlsafe())


def check_login(con: sqlite3.Connection, email: str, password: str) -> User | None:
    """The user, or None. Takes as long for an unknown email as for a wrong password."""
    dummy = _dummy_hash()
    try:
        email = normalize_email(email)
    except AccountError:
        email = ""
    row = con.execute("SELECT user_id, email, is_owner, password_hash FROM users "
                      "WHERE email = ?", [email]).fetchone()
    correct = verify_password(row[3] if row else dummy, password)
    return User(row[0], row[1], bool(row[2])) if row and correct else None


def _token_hash(token: str) -> str:
    # Plain SHA-256 is enough here: the token is 256 random bits, so it can't be guessed.
    return hashlib.sha256(token.encode()).hexdigest()


def csrf_token(token: str) -> str:
    """The value a page must send with every change. Tied to the session, never stored."""
    return hmac.new(token.encode(), b"csrf", "sha256").hexdigest()


def start_session(con: sqlite3.Connection, user: User) -> str:
    """Start a session and return its token, which is known only to the browser."""
    token, now = secrets.token_urlsafe(32), int(time.time())
    con.execute("DELETE FROM sessions WHERE created_at <= ? OR used_at <= ?",
                [now - SESSION_SECONDS, now - IDLE_SECONDS])
    con.execute("INSERT INTO sessions VALUES (?, ?, ?, ?)",
                [_token_hash(token), user.user_id, now, now])
    return token


def session_user(con: sqlite3.Connection, token: str) -> User | None:
    """Who this session belongs to, or None if it is unknown or has ended."""
    now, hashed = int(time.time()), _token_hash(token)
    row = con.execute(
        "SELECT user_id, email, is_owner, used_at FROM sessions JOIN users USING (user_id) "
        "WHERE token_hash = ? AND sessions.created_at > ? AND used_at > ?",
        [hashed, now - SESSION_SECONDS, now - IDLE_SECONDS]).fetchone()
    if not row:
        return None
    if now - row[3] >= 60:  # at most one write a minute, not one per request
        con.execute("UPDATE sessions SET used_at = ? WHERE token_hash = ?", [now, hashed])
    return User(row[0], row[1], bool(row[2]))


def end_session(con: sqlite3.Connection, token: str) -> None:
    con.execute("DELETE FROM sessions WHERE token_hash = ?", [_token_hash(token)])
