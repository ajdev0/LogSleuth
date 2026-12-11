"""DuckDB storage. Only redacted records ever reach this module."""
from __future__ import annotations

import json
import os
from collections.abc import Iterable

import duckdb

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
"""


def connect(path: str | None = None) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(path or os.environ.get("LOGSLEUTH_DB", "logsleuth.duckdb"))
    con.execute(SCHEMA)
    return con


def insert_records(con, records: Iterable[LogRecord], run_id: str, batch: int = 1000) -> int:
    sql = "INSERT INTO logs VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
    n, buf = 0, []
    for r in records:
        buf.append((r.ts, r.service, r.level, r.request_id,
                    r.message, r.raw, r.source, run_id))
        if len(buf) >= batch:
            con.executemany(sql, buf)
            n += len(buf)
            buf.clear()
    if buf:
        con.executemany(sql, buf)
        n += len(buf)
    return n


def record_run(con, run_id: str, files: list[str], lines: int, counts: dict) -> None:
    con.execute("INSERT INTO runs (run_id, files, lines, pii_counts) VALUES (?, ?, ?, ?)",
                [run_id, json.dumps(files), lines, json.dumps(counts)])


def search(con, text=None, service=None, level=None, limit=50):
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