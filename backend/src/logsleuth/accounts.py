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
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from logsleuth import audit

MIN_PASSWORD, MAX_PASSWORD = 15, 128
SESSION_SECONDS = 7 * 24 * 3600  # a login lasts at most this long
IDLE_SECONDS = 12 * 3600  # and ends sooner if it isn't used
# One script per version of the file. Each runs once, in order; released ones never change.
UPGRADES = ["""
CREATE TABLE users (
    user_id TEXT PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    is_owner INTEGER NOT NULL DEFAULT 0 CHECK (is_owner IN (0, 1)),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
) STRICT;
-- The database itself allows only one owner, even if two commands run at once.
CREATE UNIQUE INDEX one_owner ON users (is_owner) WHERE is_owner = 1;
""", """
-- Only a hash of the token: a copy of this file can't be used to sign in.
CREATE TABLE sessions (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users ON DELETE CASCADE,
    created_at INTEGER NOT NULL,
    used_at INTEGER NOT NULL
) STRICT;
""", """
CREATE TABLE projects (
    project_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
) STRICT;
CREATE TABLE memberships (
    user_id TEXT NOT NULL REFERENCES users ON DELETE CASCADE,
    project_id TEXT NOT NULL REFERENCES projects ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('admin', 'member')),
    PRIMARY KEY (user_id, project_id)
) STRICT;
INSERT INTO projects (project_id) VALUES ('default');
-- An owner from before projects existed keeps the logs they could already see.
INSERT INTO memberships SELECT user_id, 'default', 'admin' FROM users WHERE is_owner = 1;
""", """
-- Lets a program send logs to one project. Only a hash is kept, as for sessions.
CREATE TABLE ingest_tokens (
    token_id TEXT PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    project_id TEXT NOT NULL REFERENCES projects ON DELETE CASCADE,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
) STRICT;
-- No references: entries stay when the person or project is deleted.
CREATE TABLE audit_log (
    entry_id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    project_id TEXT,
    detail TEXT NOT NULL
) STRICT;
CREATE TRIGGER audit_log_keeps_entries BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit log entries cannot be deleted'); END;
CREATE TRIGGER audit_log_is_final BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit log entries cannot be changed'); END;
"""]
VERSION = len(UPGRADES)  # an older LogSleuth refuses a file with a higher version

_hasher = PasswordHasher()  # Argon2id, 64 MiB per password
_hashing = threading.Semaphore(2)  # so many logins at once can't use up the memory


class AccountError(Exception):
    """A problem to show to the person, such as a password that is too short."""


def default_path() -> Path:
    """LOGSLEUTH_ACCOUNTS_DB, or accounts.db in the folder of the log database."""
    if path := os.environ.get("LOGSLEUTH_ACCOUNTS_DB"):
        return Path(path)
    return Path(os.environ.get("LOGSLEUTH_DB", "logsleuth.duckdb")).with_name("accounts.db")


def _version(con: sqlite3.Connection) -> int:
    return con.execute("PRAGMA user_version").fetchone()[0]


def connect(path: Path | None = None) -> sqlite3.Connection:
    """Open the accounts file, creating it if missing. Only this system user can read it."""
    path = path or default_path()
    # Created with these permissions from the start, so it is never readable by others.
    os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
    con = sqlite3.connect(path, timeout=10, autocommit=True)
    try:
        con.execute("PRAGMA foreign_keys = ON")  # deleting a user ends their sessions
        if _version(con) > VERSION:
            raise AccountError(f"{path} was made by a newer version of LogSleuth.")
        if _version(con) < VERSION:
            con.execute("BEGIN IMMEDIATE")
            # Read again: another process may have upgraded it while this one waited.
            for script in UPGRADES[_version(con):]:
                con.executescript(script)
            con.execute(f"PRAGMA user_version = {VERSION}")
            con.execute("COMMIT")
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
    user_id, password_hash = uuid.uuid4().hex, hash_password(password)
    try:
        with transaction(con):
            con.execute("INSERT INTO users (user_id, email, password_hash, is_owner) "
                        "VALUES (?, ?, ?, 1)", [user_id, email, password_hash])
            # Whoever sets LogSleuth up runs the first project. In later ones they have a role
            # only if they are added.
            con.execute("INSERT INTO memberships SELECT ?, project_id, 'admin' FROM projects "
                        "WHERE project_id = 'default'", [user_id])
            audit.record(con, audit.TERMINAL, "create_owner", detail=email)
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


def has_account(con: sqlite3.Connection, email: str) -> bool:
    return con.execute("SELECT 1 FROM users WHERE email = ?", [email]).fetchone() is not None


@contextmanager
def transaction(con: sqlite3.Connection) -> Iterator[None]:
    """A change and its audit log entry: both are saved, or neither."""
    con.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        con.execute("ROLLBACK")
        raise
    con.execute("COMMIT")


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


def list_projects(con: sqlite3.Connection) -> list[str]:
    return [p for (p,) in con.execute("SELECT project_id FROM projects ORDER BY project_id")]


def create_project(con: sqlite3.Connection, name: str) -> None:
    """Create a project with the owner, if there is one, as its first admin."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", name):
        raise AccountError("Use up to 40 lowercase letters, digits and dashes for the name.")
    try:
        with transaction(con):
            con.execute("INSERT INTO projects (project_id) VALUES (?)", [name])
            con.execute("INSERT INTO memberships SELECT user_id, ?, 'admin' FROM users "
                        "WHERE is_owner = 1", [name])
            audit.record(con, audit.TERMINAL, "create_project", name)
    except sqlite3.IntegrityError as e:
        raise AccountError(f'There is already a project "{name}".') from e


TOKEN_PREFIX = "lsi_"  # so secret scanners, and people, can recognize a leaked one


@dataclass(frozen=True)
class IngestToken:
    """A program that may send logs to one project."""
    token_id: str
    name: str
    project: str


def create_token(con: sqlite3.Connection, project: str, name: str) -> tuple[IngestToken, str]:
    """Create a token. Its secret is returned once and can't be shown again."""
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9 ._-]{0,39}", name):
        raise AccountError("Use up to 40 letters, digits, spaces, dots and dashes for the name.")
    token, secret = IngestToken(secrets.token_hex(4), name, project), TOKEN_PREFIX + secrets.token_urlsafe(32)
    con.execute("INSERT INTO ingest_tokens (token_id, token_hash, project_id, name) "
                "VALUES (?, ?, ?, ?)", [token.token_id, _token_hash(secret), project, name])
    return token, secret


def list_tokens(con: sqlite3.Connection, project: str) -> list[tuple[IngestToken, str]]:
    """The project's tokens and when each was created."""
    return [(IngestToken(*row[:3]), row[3]) for row in con.execute(
        "SELECT token_id, name, project_id, created_at FROM ingest_tokens WHERE project_id = ? "
        "ORDER BY created_at, token_id", [project])]


def find_token(con: sqlite3.Connection, secret: str) -> IngestToken | None:
    """The token with this secret, or None if it is unknown or was revoked."""
    row = con.execute("SELECT token_id, name, project_id FROM ingest_tokens WHERE token_hash = ?",
                      [_token_hash(secret)]).fetchone()
    return IngestToken(*row) if row else None


def revoke_token(con: sqlite3.Connection, project: str, token_id: str) -> IngestToken:
    """Delete a token of this project. It stops working at once."""
    row = con.execute("DELETE FROM ingest_tokens WHERE token_id = ? AND project_id = ? "
                      "RETURNING token_id, name, project_id", [token_id, project]).fetchone()
    if not row:
        raise AccountError("This project has no token with this ID. `logsleuth tokens` lists them.")
    return IngestToken(*row)


def projects_of(con: sqlite3.Connection, user: User) -> list[tuple[str, str]]:
    """The projects this user has a role in, as (project, role)."""
    return con.execute("SELECT project_id, role FROM memberships WHERE user_id = ? "
                       "ORDER BY project_id", [user.user_id]).fetchall()
