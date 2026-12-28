"""Command-line interface: `logsleuth ingest` and `logsleuth search`.

A thin layer: all logic lives in parser, redactor and store, which the API
uses too, so behavior is identical in the CLI and the web UI.
"""
import uuid
from pathlib import Path
from typing import Annotated

import typer

from logsleuth import store
from logsleuth.ask import answer
from logsleuth.guard import PromptBlocked
from logsleuth.issues import build_issues
from logsleuth.parser import read_lines
from logsleuth.pipeline import Pipeline
from logsleuth.prompt import format_line
from logsleuth.redactor import Redactor

app = typer.Typer(help="LogSleuth: privacy-first log investigation.")
LOG_SUFFIXES = {".log", ".jsonl", ".json", ".txt"}
SKIP = {"pii_truth.jsonl"}  # the benchmark's answer key is not a log file


def _files(paths: list[Path]):
    """Expand folders into the log files inside them."""
    for p in paths:
        if p.is_dir():
            yield from sorted(f for f in p.rglob("*")
                              if f.suffix in LOG_SUFFIXES and f.name not in SKIP)
        else:
            yield p


@app.command()
def ingest(paths: list[Path],
           workers: Annotated[int, typer.Option(
               min=1, help="Processes that parse and redact. More is faster on big files.")] = 1):
    """Parse, redact and store log files or folders."""
    # Load the key first: if it's missing we stop before reading any data.
    redactor = Redactor.from_env()
    con = store.connect()
    run_id = uuid.uuid4().hex[:12]
    files = list(_files(paths))
    total = 0
    with Pipeline(redactor, workers) as pipeline:
        for f in files:
            # Lazy pipeline: parse -> redact -> insert, a batch at a time.
            # Raw data never reaches the database, and memory stays flat.
            n = store.insert_records(con, pipeline.run(read_lines(f), f.name), run_id)
            typer.echo(f"{f.name}: {n} lines")
            total += n
    store.record_run(con, run_id, [f.name for f in files], total, dict(redactor.counts))
    con.close()
    typer.echo(f"Run {run_id}: {total} lines stored. PII masked: {dict(redactor.counts)}")


@app.command()
def search(text: Annotated[str | None, typer.Argument()] = None,
           service: str | None = None, level: str | None = None, limit: int = 20):
    """Search stored logs."""
    con = store.connect(read_only=True)
    for ts, svc, lvl, msg in store.search(con, text, service, level, limit):
        when = f"{ts:%H:%M:%S}" if ts else "--:--:--"
        typer.echo(f"{when} {svc or '?':<13} {lvl or '?':<5} {msg}")

@app.command()
def issues(limit: int = 10):
    """Show distinct problems, biggest first."""
    con = store.connect(read_only=True)
    for i in build_issues(store.rows_for_issues(con))[:limit]:
        last = f"{i.last_seen:%H:%M:%S}" if i.last_seen else "--:--:--"
        typer.echo(f"{i.count:>6}  {i.level:<5} last {last}  "
                   f"[{', '.join(sorted(i.services))}]  {i.template}")

@app.command()
def trace(request_id: str):
    """Show one request's journey across services, with timing."""
    con = store.connect(read_only=True)
    rows = store.trace(con, request_id)
    if not rows:
        typer.echo(f"No lines found for {request_id}")
        raise typer.Exit(1)
    start = rows[0][0]
    for ts, svc, lvl, msg in rows:
        # Time since the first line: shows where a request spent its time.
        offset = f"+{(ts - start).total_seconds() * 1000:.0f}ms" if ts and start else "?"
        typer.echo(f"{offset:>8}  {svc or '?':<13} {lvl or '?':<5} {msg}")
                
@app.command()
def ask(question: str):
    """Ask a question about your logs, answered by a local LLM."""
    con = store.connect(read_only=True)
    try:
        result = answer(con, question)
    except PromptBlocked as e:
        typer.echo(str(e))
        raise typer.Exit(2)
    typer.echo(result.text)
    # Warnings belong to the answer, so show them right after it.
    for warning in result.warnings:
        typer.echo(f"Warning: {warning}")
    typer.echo("\nEvidence lines:")
    for n, row in enumerate(result.lines, 1):
        typer.echo(f"[{n}] {format_line(row)}")