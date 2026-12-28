"""HTTP API used by the web UI.

The API is read-only for now: data enters only through `logsleuth ingest`,
which redacts before storing. Signing in is handled in auth.py.
"""

import json
import logging
from collections.abc import Iterator
from contextlib import closing
from datetime import datetime
from typing import Annotated

import duckdb
import httpx
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from logsleuth import accounts, audit, auth, store
from logsleuth.access import Action
from logsleuth.ask import answer, prepare, stream_answer
from logsleuth.guard import PromptBlocked, ScopeError, check_scope
from logsleuth.issues import current_issues

logger = logging.getLogger("uvicorn.error")

# Every endpoint needs a login, except those listed in auth.OPEN. The generated API docs
# would be outside that rule, so they are switched off.
app = FastAPI(title="LogSleuth", version="0.1.0", dependencies=[Depends(auth.require_login)],
              docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(auth.router)


@app.exception_handler(ScopeError)
def stop_on_scope_error(request: Request, error: ScopeError) -> JSONResponse:
    """Logs of another project were about to be used. Refuse, and leave a trace for the operator."""
    logger.error("Scope check stopped %s", request.url.path)
    return JSONResponse(status_code=500, content={"detail": str(error)})


def get_con() -> Iterator[duckdb.DuckDBPyConnection]:
    """Give each request its own short-lived, read-only connection.

    Read-only: an endpoint bug can never modify data (least privilege).
    Short-lived: DuckDB allows one writer at a time, so holding a connection
    open would block `logsleuth ingest` from running.
    """
    try:
        con = store.connect(read_only=True)
    except store.NeedsMigration as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    try:
        yield con
    finally:
        con.close()


# Everything about logs is below /projects/{project}. Endpoints get the project's name only
# from these two, which check the role first.
project_api = APIRouter(prefix="/projects/{project}")
Readable = Annotated[str, Depends(auth.allowed(Action.READ))]
Askable = Annotated[str, Depends(auth.allowed(Action.ASK))]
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


def _shown(project: str, rows: list[tuple]) -> list[LogLine]:
    """The only way log lines leave the API: after checking that they are the project's."""
    check_scope(project, rows)
    return [LogLine(ts=r[0], service=r[1], level=r[2], message=r[3]) for r in rows]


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


@project_api.get("/logs", response_model=list[LogLine])
def logs(project: Readable, con: Con, q: str | None = None, service: str | None = None,
         level: str | None = None,
         # Capped so one request can't pull millions of rows and freeze the server.
         limit: Annotated[int, Query(ge=1, le=500)] = 50):
    """Search stored (already redacted) logs, newest first."""
    return _shown(project, store.search(con, project, q, service, level, limit))


@project_api.get("/runs", response_model=list[Run])
def runs(project: Readable, con: Con, limit: Annotated[int, Query(ge=1, le=100)] = 20):
    """List recent ingest runs with counts of what was redacted."""
    found = store.list_runs(con, project, limit)
    check_scope(project, found)
    return found

class IssueOut(BaseModel):
    """One distinct problem, as shown in the Issues list."""
    template: str
    level: str
    count: int
    services: list[str]
    first_seen: datetime | None
    last_seen: datetime | None
    sample: str


@project_api.get("/issues", response_model=list[IssueOut])
def issues(project: Readable, con: Con, limit: Annotated[int, Query(ge=1, le=200)] = 50):
    """Distinct warning-and-above problems, biggest first."""
    return [IssueOut(template=i.template, level=i.level, count=i.count,
                     services=sorted(i.services), first_seen=i.first_seen,
                     last_seen=i.last_seen, sample=i.sample)
            for i in current_issues(con, project)[:limit]]


@project_api.get("/trace/{request_id}", response_model=list[LogLine])
def trace(project: Readable, con: Con,
          # Only safe ID characters: rejects junk before it reaches the database.
          request_id: Annotated[str, Path(pattern=r"^[\w-]{1,64}$")]):
    """Every line for one request across all services, in time order."""
    rows = store.trace(con, project, request_id)
    if not rows:
        raise HTTPException(status_code=404, detail="No lines for this request ID")
    return _shown(project, rows)

class AskIn(BaseModel):
    """A question about the logs."""
    # Capped length: keeps prompts small and stops oversized requests.
    question: str = Field(min_length=3, max_length=500)


class AskOut(BaseModel):
    """The model's answer plus the numbered evidence it was given, for citations."""
    answer: str
    evidence: list[LogLine]
    warnings: list[str] = []  # what the output guardrails changed, shown in the UI


def record_question(project: Askable, body: AskIn,
                    session: Annotated[auth.Session, Depends(auth.require_session)]) -> None:
    """Runs before the question is answered, so no question goes unrecorded."""
    with closing(accounts.connect()) as con:
        audit.record(con, session.user.email, "ask", project, audit.mask(body.question))


@project_api.post("/ask", response_model=AskOut, dependencies=[Depends(record_question)])
def ask_question(project: Askable, body: AskIn, con: Con):
    """Answer a question about the logs with the local LLM, citing evidence lines."""
    try:
        result = answer(con, project, body.question)
    except PromptBlocked as e:
        # 422: the request itself is the problem (it contains raw sensitive data).
        raise HTTPException(status_code=422, detail=str(e)) from e
    except httpx.HTTPError as e:
        # 503: our dependency is down; the user can retry once Ollama is running.
        raise HTTPException(status_code=503,
                            detail="The local model is unavailable. Is Ollama running?") from e
    return AskOut(
        answer=result.text,
        evidence=_shown(project, result.lines),
        warnings=result.warnings,
    )

@project_api.get("/flags", response_model=list[LogLine])
def flags(project: Readable, con: Con):
    """Log lines that look like attempts to manipulate the AI (prompt injection)."""
    return _shown(project, store.injection_attempts(con, project))

def _sse(event: dict) -> str:
    """One Server-Sent Event: a 'data:' line, then a blank line."""
    return f"data: {json.dumps(event)}\n\n"


@project_api.post("/ask/stream", dependencies=[Depends(record_question)])
def ask_stream(project: Askable, body: AskIn, con: Con):
    """Like /ask, but sends the answer piece by piece as Server-Sent Events."""
    # Do all database work and the input guard BEFORE streaming starts, so a
    # blocked prompt still gets a proper 422 and no connection is held open.
    try:
        prepared = prepare(con, project, body.question)
    except PromptBlocked as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    evidence = [line.model_dump(mode="json") for line in _shown(project, prepared.lines)]

    def events():
        yield _sse({"type": "evidence", "evidence": evidence})
        try:
            for event in stream_answer(prepared):
                yield _sse(event)
        except httpx.HTTPError:
            # The status code is already sent, so report the failure as an event.
            yield _sse({"type": "error",
                        "message": "The local model is unavailable. Is Ollama running?"})

    return StreamingResponse(events(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",  # tells nginx to pass pieces through immediately
    })


app.include_router(project_api)  # after all its endpoints are defined
