"""HTTP API used by the web UI.

The API is read-only for now: data enters only through `logsleuth ingest`,
which redacts before storing. An upload endpoint will come with authentication.
"""
from collections.abc import Iterator
from datetime import datetime
from typing import Annotated

import duckdb
from fastapi import Depends, FastAPI, Query
from pydantic import BaseModel

from logsleuth import store

app = FastAPI(title="LogSleuth", version="0.1.0")


def get_con() -> Iterator[duckdb.DuckDBPyConnection]:
    """Give each request its own short-lived, read-only connection.

    Read-only: an endpoint bug can never modify data (least privilege).
    Short-lived: DuckDB allows one writer at a time, so holding a connection
    open would block `logsleuth ingest` from running.
    """
    con = store.connect(read_only=True)
    try:
        yield con
    finally:
        con.close()


Con = Annotated[duckdb.DuckDBPyConnection, Depends(get_con)]


class LogLine(BaseModel):
    """One log line as returned to clients.

    `raw` is deliberately left out: the UI doesn't need it, and the less
    data leaves the API, the smaller the risk if something goes wrong.
    """
    ts: datetime | None
    service: str | None
    level: str | None
    message: str


class Run(BaseModel):
    """Summary of one ingest run. Feeds the Privacy Report page."""
    run_id: str
    started_at: datetime
    files: list[str]
    lines: int
    pii_counts: dict[str, int]


@app.get("/health")
def health():
    """Liveness check for Docker and monitoring."""
    return {"status": "ok"}


@app.get("/logs", response_model=list[LogLine])
def logs(con: Con, q: str | None = None, service: str | None = None,
         level: str | None = None,
         # Capped so one request can't pull millions of rows and freeze the server.
         limit: Annotated[int, Query(ge=1, le=500)] = 50):
    """Search stored (already redacted) logs, newest first."""
    rows = store.search(con, q, service, level, limit)
    return [LogLine(ts=r[0], service=r[1], level=r[2], message=r[3]) for r in rows]


@app.get("/runs", response_model=list[Run])
def runs(con: Con, limit: Annotated[int, Query(ge=1, le=100)] = 20):
    """List recent ingest runs with counts of what was redacted."""
    return store.list_runs(con, limit)