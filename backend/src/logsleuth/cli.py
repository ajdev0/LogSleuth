"""Command-line interface: logsleuth ingest / search."""
import uuid
from pathlib import Path
from typing import Annotated

import typer

from logsleuth import store
from logsleuth.parser import parse_file
from logsleuth.redactor import Redactor

app = typer.Typer(help="LogSleuth: privacy-first log investigation.")
LOG_SUFFIXES = {".log", ".jsonl", ".json", ".txt"}
SKIP = {"pii_truth.jsonl"}  # the benchmark's answer key is not a log file


def _files(paths: list[Path]):
    for p in paths:
        if p.is_dir():
            yield from sorted(f for f in p.rglob("*")
                              if f.suffix in LOG_SUFFIXES and f.name not in SKIP)
        else:
            yield p


@app.command()
def ingest(paths: list[Path]):
    """Parse, redact and store log files or folders."""
    redactor = Redactor.from_env()
    con = store.connect()
    run_id = uuid.uuid4().hex[:12]
    files = list(_files(paths))
    total = 0
    for f in files:
        n = store.insert_records(
            con, (redactor.redact_record(r) for r in parse_file(f)), run_id)
        typer.echo(f"{f.name}: {n} lines")
        total += n
    store.record_run(con, run_id, [f.name for f in files], total, dict(redactor.counts))
    typer.echo(f"Run {run_id}: {total} lines stored. PII masked: {dict(redactor.counts)}")


@app.command()
def search(text: Annotated[str | None, typer.Argument()] = None,
           service: str | None = None, level: str | None = None, limit: int = 20):
    """Search stored logs."""
    con = store.connect()
    for ts, svc, lvl, msg in store.search(con, text, service, level, limit):
        when = f"{ts:%H:%M:%S}" if ts else "--:--:--"
        typer.echo(f"{when} {svc or '?':<13} {lvl or '?':<5} {msg}")