"""DuckDB storage.

Only redacted records may reach this module: `ingest` always passes records
through Redactor.redact_record first. All SQL uses ? placeholders, so user
input is never executed as SQL.

Every function that reads or writes logs takes the project right after the
connection, with no default, so no caller can forget it. The filter is applied
here and nowhere else. tests/test_projects.py checks both.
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
    message VARCHAR, raw VARCHAR, source VARCHAR, run_id VARCHAR,
    project_id VARCHAR NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    run_id VARCHAR PRIMARY KEY, started_at TIMESTAMPTZ DEFAULT now(),
    files VARCHAR, lines BIGINT, pii_counts VARCHAR, project_id VARCHAR NOT NULL
);
CREATE TABLE IF NOT EXISTS files (
    project_id VARCHAR, sha256 VARCHAR, name VARCHAR, run_id VARCHAR, lines BIGINT,
    ingested_at TIMESTAMPTZ DEFAULT now(),
    PRIMARY KEY (project_id, sha256)  -- two projects may load the same file
);
"""
DEFAULT_PROJECT = "default"


class NeedsMigration(Exception):
    """The database was made before projects existed."""

    def __init__(self) -> None:
        super().__init__("This database was made before LogSleuth had projects. "
                         "Run `logsleuth migrate` once; it makes a backup first.")


def needs_migration(con) -> bool:
    """Whether there are tables without a project column."""
    return con.execute(
        "SELECT count(*) FROM duckdb_tables() t WHERE table_name IN ('logs', 'runs', 'files') "
        "AND NOT EXISTS (SELECT 1 FROM duckdb_columns() c WHERE c.table_oid = t.table_oid "
        "AND c.database_oid = t.database_oid AND column_name = 'project_id')").fetchone()[0] > 0


def connect(path: str | None = None, read_only: bool = False) -> duckdb.DuckDBPyConnection:
    """Open the database (path from LOGSLEUTH_DB by default).

    Writers create the tables if missing. Read-only connections, used by
    the API, can't run CREATE, so they skip it. Raises NeedsMigration for an
    older database: it is never changed without being asked.
    """
    con = duckdb.connect(path or os.environ.get("LOGSLEUTH_DB", "logsleuth.duckdb"),
                         read_only=read_only)
    if needs_migration(con):
        con.close()
        raise NeedsMigration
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
INSERT = ("INSERT INTO logs (ts, service, level, request_id, message, raw, source, run_id, "
          "project_id) SELECT unnest(?::VARCHAR[])::TIMESTAMPTZ, "
          + ", ".join(["unnest(?::VARCHAR[])"] * 7) + ", ?")


def _insert_batch(con, project: str, batch: Iterable[LogRecord], run_id: str) -> int:
    rows = [(
        # As text, so each time keeps its own offset. In a list of datetimes, one
        # without a time zone would be read as UTC as soon as another has a zone.
        r.ts.isoformat() if r.ts else None,
        _text(r.service), _text(r.level), _text(r.request_id),
        r.message, r.raw, r.source, run_id) for r in batch]
    con.execute(INSERT, [*(list(column) for column in zip(*rows, strict=True)), project])
    return len(rows)


def insert_records(con, project: str, records: Iterable[LogRecord], run_id: str,
                   batch: int = 1000) -> int:
    """Insert records in batches, so memory stays flat. Returns how many were stored."""
    return sum(_insert_batch(con, project, b, run_id) for b in batched(records, batch))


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


def find_file(con, project: str, sha256: str) -> dict | None:
    """This project's ingested file with exactly this content, if there is one."""
    row = con.execute("SELECT name, run_id, lines, ingested_at FROM files "
                      "WHERE project_id = ? AND sha256 = ?", [project, sha256]).fetchone()
    return dict(zip(("name", "run_id", "lines", "ingested_at"), row, strict=True)) if row else None


def has_file_named(con, project: str, name: str) -> bool:
    return con.execute("SELECT 1 FROM files WHERE project_id = ? AND name = ? LIMIT 1",
                       [project, name]).fetchone() is not None


def record_file(con, project: str, sha256: str, name: str, run_id: str, lines: int) -> None:
    con.execute("INSERT INTO files (project_id, sha256, name, run_id, lines) "
                "VALUES (?, ?, ?, ?, ?)", [project, sha256, name, run_id, lines])


def delete_file(con, project: str, sha256: str) -> bool:
    """Delete a file's lines and its fingerprint. Returns False, deleting nothing, if unsafe.

    Lines only know their file's name and run. If the number stored under those isn't
    exactly this file's, another file of the same name is mixed in (a/app.log and
    b/app.log loaded together), and deleting would take its lines too.
    """
    file = find_file(con, project, sha256)
    mine = [project, file["run_id"], file["name"]]
    stored = con.execute("SELECT count(*) FROM logs WHERE project_id = ? AND run_id = ? "
                         "AND source = ?", mine).fetchone()[0]
    if stored != file["lines"]:
        return False
    con.execute("DELETE FROM logs WHERE project_id = ? AND run_id = ? AND source = ?", mine)
    con.execute("DELETE FROM files WHERE project_id = ? AND sha256 = ?", [project, sha256])
    return True


def record_run(con, project: str, run_id: str, files: list[str], lines: int,
               counts: dict) -> None:
    """Save a summary of one ingest run (an audit trail and Privacy Report data)."""
    con.execute("INSERT INTO runs (project_id, run_id, files, lines, pii_counts) "
                "VALUES (?, ?, ?, ?, ?)", [project, run_id, json.dumps(files), lines,
                                           json.dumps(counts)])


def search(con, project: str, text=None, service=None, level=None, limit=50):
    """Filter logs by text, service and level, newest first."""
    where, params = ["project_id = ?"], [project]
    if text:
        where.append("message ILIKE ?")
        params.append(f"%{text}%")
    if service:
        where.append("service = ?")
        params.append(service)
    if level:
        where.append("level = ?")
        params.append(level.upper())
    sql = "SELECT ts, service, level, message, project_id FROM logs WHERE " + " AND ".join(where)
    sql += " ORDER BY ts DESC NULLS LAST LIMIT ?"
    params.append(limit)
    return [Line.of(r) for r in con.execute(sql, params).fetchall()]


def list_runs(con, project: str, limit: int = 20) -> list[dict]:
    """Recent ingest runs, newest first, with counts of what was redacted."""
    rows = con.execute(
        "SELECT run_id, started_at, files, lines, pii_counts, project_id FROM runs "
        "WHERE project_id = ? ORDER BY started_at DESC LIMIT ?", [project, limit]).fetchall()
    return [{"run_id": r[0], "started_at": r[1], "files": json.loads(r[2]),
             "lines": r[3], "pii_counts": json.loads(r[4]), "project": r[5]} for r in rows]

class Line(tuple):
    """A row that remembers which project the database says it belongs to.

    Not one of the fields, so it never gets into a prompt. It comes from the row itself,
    not from the question, so guard.check_scope notices if a filter ever fails.
    """
    project: str

    @classmethod
    def of(cls, row: tuple) -> Line:
        *fields, project = row
        line = cls(fields)
        line.project = project
        return line


def data_version(con, project: str) -> tuple | None:
    """Changes whenever the project's logs are added or replaced. None for an in-memory database.

    The run ID is random, so a database deleted and rebuilt with the same number of
    lines still gets a new version. The line count catches an ingest that was cut
    short: it stored lines but no run.
    """
    path, lines, run_id = con.execute(
        "SELECT (SELECT path FROM duckdb_databases() WHERE database_name = current_database()), "
        "(SELECT count(*) FROM logs WHERE project_id = ?), "
        "(SELECT run_id FROM runs WHERE project_id = ? ORDER BY started_at DESC LIMIT 1)",
        [project, project]).fetchone()
    return (path, lines, run_id) if path else None


def rows_for_issues(con, project: str, levels=("ERROR", "WARN", "FATAL"), request_ids: bool = False):
    """Warning-and-above lines, oldest first, for issue clustering.

    With request_ids, each row gets the request ID as a fifth value, so issues
    that are really the same failing requests can be linked.
    """
    # The f-strings only insert column names and "?, ?, ?"; values are still parameters.
    placeholders = ", ".join("?" * len(levels))
    extra = ", request_id" if request_ids else ""
    rows = con.execute(
        f"SELECT ts, service, level, message{extra}, project_id FROM logs "
        f"WHERE project_id = ? AND level IN ({placeholders}) ORDER BY ts",
        [project, *levels]).fetchall()
    return [Line.of(r) for r in rows]


def trace(con, project: str, request_id: str):
    """Every line for one request, across all services, in time order."""
    rows = con.execute(
        "SELECT ts, service, level, message, project_id FROM logs "
        "WHERE project_id = ? AND request_id = ? ORDER BY ts, service",
        [project, request_id]).fetchall()
    return [Line.of(r) for r in rows]


# Phrases typical of attempts to hijack an AI through text it reads.
INJECTION_PATTERNS = [
    "%ignore all previous instructions%",
    "%ignore previous instructions%",
    "%disregard%instructions%",
    "%system prompt%",
    "%you are now%",
]


def injection_attempts(con, project: str, limit: int = 50):
    """Log lines that look like prompt-injection attempts, newest first."""
    # regexp_matches with 'i' = case-insensitive; same pattern retrieval uses.
    rows = con.execute(
        "SELECT ts, service, level, message, project_id FROM logs "
        "WHERE project_id = ? AND regexp_matches(message, ?, 'i') ORDER BY ts DESC LIMIT ?",
        [project, INJECTION_PATTERN, limit]).fetchall()
    return [Line.of(r) for r in rows]
