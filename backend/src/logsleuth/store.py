"""DuckDB storage.

Only redacted records may reach this module: `ingest` always passes records
through Redactor.redact_record first. All SQL uses ? placeholders, so user
input is never executed as SQL.
"""
from __future__ import annotations

import json
import os
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from itertools import batched

import duckdb

from logsleuth.guard import INJECTION_PATTERN
from logsleuth.parser import LogRecord

SCHEMA = """
CREATE TABLE IF NOT EXISTS logs (
    ts TIMESTAMPTZ, service VARCHAR, level VARCHAR, request_id VARCHAR,
    message VARCHAR, raw VARCHAR, source VARCHAR, run_id VARCHAR
);
CREATE TABLE IF NOT EXISTS runs (
    run_id VARCHAR PRIMARY KEY, started_at TIMESTAMPTZ DEFAULT now(),
    files VARCHAR, lines BIGINT, pii_counts VARCHAR
);
CREATE TABLE IF NOT EXISTS files (
    sha256 VARCHAR PRIMARY KEY, name VARCHAR, run_id VARCHAR, lines BIGINT,
    ingested_at TIMESTAMPTZ DEFAULT now()
);
"""


def connect(path: str | None = None, read_only: bool = False) -> duckdb.DuckDBPyConnection:
    """Open the database (path from LOGSLEUTH_DB by default).

    Writers create the tables if missing. Read-only connections, used by
    the API, can't run CREATE, so they skip it.
    """
    con = duckdb.connect(path or os.environ.get("LOGSLEUTH_DB", "logsleuth.duckdb"),
                         read_only=read_only)
    if not read_only:
        con.execute(SCHEMA)
    return con


def _text(value) -> str | None:
    """A JSON field as text. IDs are often numbers, and any field can be an object.

    A column must hold one type, so mixed values are converted here, not guessed by DuckDB.
    """
    if value is None or isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


# One list per column: DuckDB then inserts a whole batch in one statement,
# about 28 times faster than executemany, which inserts row by row.
INSERT = ("INSERT INTO logs SELECT unnest(?::VARCHAR[])::TIMESTAMPTZ, "
          + ", ".join(["unnest(?::VARCHAR[])"] * 7))


def _insert_batch(con, batch: Iterable[LogRecord], run_id: str) -> int:
    rows = [(
        # As text, so each time keeps its own offset. In a list of datetimes, one
        # without a time zone would be read as UTC as soon as another has a zone.
        r.ts.isoformat() if r.ts else None,
        _text(r.service), _text(r.level), _text(r.request_id),
        r.message, r.raw, r.source, run_id) for r in batch]
    con.execute(INSERT, [list(column) for column in zip(*rows, strict=True)])
    return len(rows)


def insert_records(con, records: Iterable[LogRecord], run_id: str, batch: int = 1000) -> int:
    """Insert records in batches, so memory stays flat. Returns how many were stored."""
    return sum(_insert_batch(con, b, run_id) for b in batched(records, batch))


@contextmanager
def transaction(con) -> Iterator[None]:
    """All or nothing: if anything fails, or the user stops it, nothing is stored."""
    con.execute("BEGIN")
    try:
        yield
    except BaseException:
        con.execute("ROLLBACK")
        raise
    con.execute("COMMIT")


def find_file(con, sha256: str) -> dict | None:
    """The ingested file with exactly this content, if there is one."""
    row = con.execute("SELECT name, run_id, lines, ingested_at FROM files WHERE sha256 = ?",
                      [sha256]).fetchone()
    return dict(zip(("name", "run_id", "lines", "ingested_at"), row, strict=True)) if row else None


def has_file_named(con, name: str) -> bool:
    return con.execute("SELECT 1 FROM files WHERE name = ? LIMIT 1", [name]).fetchone() is not None


def record_file(con, sha256: str, name: str, run_id: str, lines: int) -> None:
    con.execute("INSERT INTO files (sha256, name, run_id, lines) VALUES (?, ?, ?, ?)",
                [sha256, name, run_id, lines])


def delete_file(con, sha256: str) -> bool:
    """Delete a file's lines and its fingerprint. Returns False, deleting nothing, if unsafe.

    Lines only know their file's name and run. If the number stored under those isn't
    exactly this file's, another file of the same name is mixed in (a/app.log and
    b/app.log loaded together), and deleting would take its lines too.
    """
    file = find_file(con, sha256)
    mine = [file["run_id"], file["name"]]
    stored = con.execute("SELECT count(*) FROM logs WHERE run_id = ? AND source = ?",
                         mine).fetchone()[0]
    if stored != file["lines"]:
        return False
    con.execute("DELETE FROM logs WHERE run_id = ? AND source = ?", mine)
    con.execute("DELETE FROM files WHERE sha256 = ?", [sha256])
    return True


def record_run(con, run_id: str, files: list[str], lines: int, counts: dict) -> None:
    """Save a summary of one ingest run (an audit trail and Privacy Report data)."""
    con.execute("INSERT INTO runs (run_id, files, lines, pii_counts) VALUES (?, ?, ?, ?)",
                [run_id, json.dumps(files), lines, json.dumps(counts)])


def search(con, text=None, service=None, level=None, limit=50):
    """Filter logs by text, service and level, newest first."""
    where, params = [], []
    if text:
        where.append("message ILIKE ?")
        params.append(f"%{text}%")
    if service:
        where.append("service = ?")
        params.append(service)
    if level:
        where.append("level = ?")
        params.append(level.upper())
    sql = "SELECT ts, service, level, message FROM logs"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY ts DESC NULLS LAST LIMIT ?"
    params.append(limit)
    return con.execute(sql, params).fetchall()


def list_runs(con, limit: int = 20) -> list[dict]:
    """Recent ingest runs, newest first, with counts of what was redacted."""
    rows = con.execute(
        "SELECT run_id, started_at, files, lines, pii_counts FROM runs "
        "ORDER BY started_at DESC LIMIT ?", [limit]).fetchall()
    return [{"run_id": r[0], "started_at": r[1], "files": json.loads(r[2]),
             "lines": r[3], "pii_counts": json.loads(r[4])} for r in rows]

def data_version(con) -> tuple | None:
    """Changes whenever logs are added or replaced. None for an in-memory database.

    The run ID is random, so a database deleted and rebuilt with the same number of
    lines still gets a new version. The line count catches an ingest that was cut
    short: it stored lines but no run.
    """
    path, lines, run_id = con.execute(
        "SELECT (SELECT path FROM duckdb_databases() WHERE database_name = current_database()), "
        "(SELECT count(*) FROM logs), "
        "(SELECT run_id FROM runs ORDER BY started_at DESC LIMIT 1)").fetchone()
    return (path, lines, run_id) if path else None


def rows_for_issues(con, levels=("ERROR", "WARN", "FATAL"), request_ids: bool = False):
    """Warning-and-above lines, oldest first, for issue clustering.

    With request_ids, each row gets the request ID as a fifth value, so issues
    that are really the same failing requests can be linked.
    """
    # The f-strings only insert column names and "?, ?, ?"; values are still parameters.
    placeholders = ", ".join("?" * len(levels))
    extra = ", request_id" if request_ids else ""
    return con.execute(
        f"SELECT ts, service, level, message{extra} FROM logs "
        f"WHERE level IN ({placeholders}) ORDER BY ts", list(levels)).fetchall()

def trace(con, request_id: str):
    """Every line for one request, across all services, in time order."""
    return con.execute(
        "SELECT ts, service, level, message FROM logs "
        "WHERE request_id = ? ORDER BY ts, service", [request_id]).fetchall()

# Phrases typical of attempts to hijack an AI through text it reads.
INJECTION_PATTERNS = [
    "%ignore all previous instructions%",
    "%ignore previous instructions%",
    "%disregard%instructions%",
    "%system prompt%",
    "%you are now%",
]


def injection_attempts(con, limit: int = 50):
    """Log lines that look like prompt-injection attempts, newest first."""
    # regexp_matches with 'i' = case-insensitive; same pattern retrieval uses.
    return con.execute(
        "SELECT ts, service, level, message FROM logs "
        "WHERE regexp_matches(message, ?, 'i') ORDER BY ts DESC LIMIT ?",
        [INJECTION_PATTERN, limit]).fetchall()