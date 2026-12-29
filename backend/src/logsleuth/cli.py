"""Command-line interface: `logsleuth ingest` and `logsleuth search`.

A thin layer: all logic lives in parser, redactor and store, which the API
uses too, so behavior is identical in the CLI and the web UI.
"""
import hashlib
import uuid
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Annotated

import typer

from logsleuth import accounts, audit, migrate, store
from logsleuth.ask import answer
from logsleuth.guard import PromptBlocked, ScopeError, check_scope
from logsleuth.issues import current_issues
from logsleuth.parser import read_lines
from logsleuth.pipeline import Pipeline
from logsleuth.prompt import format_line
from logsleuth.redactor import Redactor

app = typer.Typer(help="LogSleuth: privacy-first log investigation.")
LOG_SUFFIXES = {".log", ".jsonl", ".json", ".txt"}
SKIP = {"pii_truth.jsonl"}  # the benchmark's answer key is not a log file


def _project_name(name: str) -> str:
    """Refuse unknown projects, so a typo doesn't quietly start a new one."""
    try:
        with closing(accounts.connect()) as con:
            projects = accounts.list_projects(con)
    except accounts.AccountError as e:
        raise typer.BadParameter(str(e)) from e
    if name not in projects:
        raise typer.BadParameter(f"There is no project with this name. Projects: "
                                 f"{', '.join(projects)}. `logsleuth create-project` adds one.")
    return name


Project = Annotated[str, typer.Option("--project", callback=_project_name,
                                      help="The project the logs belong to.")]


def _open(read_only: bool = False):
    try:
        return store.connect(read_only=read_only)
    except store.NeedsMigration as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1) from e


@contextmanager
def _stop_on_scope_error():
    try:
        yield
    except ScopeError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from e


def _record(action: str, project: str, detail: str) -> None:
    with closing(accounts.connect()) as con:
        audit.record(con, audit.TERMINAL, action, project, detail)


def _files(paths: list[Path]):
    """Expand folders into the log files inside them."""
    for p in paths:
        if p.is_dir():
            yield from sorted(f for f in p.rglob("*")
                              if f.suffix in LOG_SUFFIXES and f.name not in SKIP)
        else:
            yield p


def _sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _ingest_file(con, project: str, pipeline: Pipeline, path: Path, run_id: str,
                 replace: bool) -> int | None:
    """Store one file, or nothing at all if it fails. Returns its line count, None if skipped."""
    sha256 = _sha256(path)
    before = store.find_file(con, project, sha256)
    if before and (not replace or before["run_id"] == run_id):
        typer.echo(f"{path.name}: skipped, the same content was already ingested as "
                   f"{before['name']} on {before['ingested_at']:%Y-%m-%d %H:%M}. "
                   "Use --replace to ingest it again.")
        return None
    if not before and store.has_file_named(con, project, path.name):
        typer.echo(f"{path.name}: note: a file with this name but other content was ingested "
                   "before. If this is the same log with new lines, its old lines are now "
                   "stored twice.")
    with store.transaction(con):
        if before and not store.delete_file(con, project, sha256):
            typer.echo(f"{path.name}: not replaced, because another file with the same name was "
                       "ingested together with it and their lines can't be told apart.")
            return None
        # Lazy pipeline: parse -> redact -> insert, a batch at a time.
        # Raw data never reaches the database, and memory stays flat.
        n = store.insert_records(con, project, pipeline.run(read_lines(path), path.name),
                                 run_id)
        if n:  # empty files all have the same content, so don't remember them
            store.record_file(con, project, sha256, path.name, run_id, n)
            # Before the lines are committed: if this fails, the file isn't stored either.
            _record("upload", project, f"{audit.mask(path.name)}, {n} lines, sha256 {sha256}")
    typer.echo(f"{path.name}: {n} lines{' (replaced)' if before else ''}")
    return n


@app.command()
def ingest(paths: list[Path],
           workers: Annotated[int, typer.Option(
               min=1, help="Processes that parse and redact. More is faster on big files.")] = 1,
           replace: Annotated[bool, typer.Option(
               "--replace", help="Ingest files again that were already ingested, "
                                 "replacing their lines.")] = False,
           project: Project = store.DEFAULT_PROJECT):
    """Parse, redact and store log files or folders. Files already ingested are skipped."""
    # Load the key first: if it's missing we stop before reading any data.
    redactor = Redactor.from_env()
    con = _open()
    run_id = uuid.uuid4().hex[:12]
    done, total, counts = [], 0, {}
    try:
        with Pipeline(redactor, workers) as pipeline:
            for f in _files(paths):
                n = _ingest_file(con, project, pipeline, f, run_id, replace)
                if n is not None:
                    done.append(f.name)
                    total += n
                    counts = dict(redactor.counts)  # only of files that were stored
    finally:
        # Also when a later file fails: the files before it are stored and need their run.
        if done:
            store.record_run(con, project, run_id, done, total, counts)
        con.close()
    if done:
        typer.echo(f"Run {run_id}: {total} lines stored. PII masked: {counts}")
    else:
        typer.echo("Nothing new to ingest.")


@app.command()
def search(text: Annotated[str | None, typer.Argument()] = None,
           service: str | None = None, level: str | None = None, limit: int = 20,
           project: Project = store.DEFAULT_PROJECT):
    """Search stored logs."""
    con = _open(read_only=True)
    rows = store.search(con, project, text, service, level, limit)
    with _stop_on_scope_error():
        check_scope(project, rows)
    for ts, svc, lvl, msg in rows:
        when = f"{ts:%H:%M:%S}" if ts else "--:--:--"
        typer.echo(f"{when} {svc or '?':<13} {lvl or '?':<5} {msg}")

@app.command()
def issues(limit: int = 10, project: Project = store.DEFAULT_PROJECT):
    """Show distinct problems, biggest first."""
    con = _open(read_only=True)
    with _stop_on_scope_error():
        found = current_issues(con, project)
    for i in found[:limit]:
        last = f"{i.last_seen:%H:%M:%S}" if i.last_seen else "--:--:--"
        typer.echo(f"{i.count:>6}  {i.level:<5} last {last}  "
                   f"[{', '.join(sorted(i.services))}]  {i.template}")

@app.command()
def trace(request_id: str, project: Project = store.DEFAULT_PROJECT):
    """Show one request's journey across services, with timing."""
    con = _open(read_only=True)
    rows = store.trace(con, project, request_id)
    with _stop_on_scope_error():
        check_scope(project, rows)
    if not rows:
        typer.echo(f"No lines found for {request_id}")
        raise typer.Exit(1)
    start = rows[0][0]
    for ts, svc, lvl, msg in rows:
        # Time since the first line: shows where a request spent its time.
        offset = f"+{(ts - start).total_seconds() * 1000:.0f}ms" if ts and start else "?"
        typer.echo(f"{offset:>8}  {svc or '?':<13} {lvl or '?':<5} {msg}")
                
@app.command()
def ask(question: str, project: Project = store.DEFAULT_PROJECT):
    """Ask a question about your logs, answered by a local LLM."""
    con = _open(read_only=True)
    _record("ask", project, audit.mask(question))
    try:
        result = answer(con, project, question)
    except (PromptBlocked, ScopeError) as e:
        typer.echo(str(e))
        raise typer.Exit(2)
    typer.echo(result.text)
    # Warnings belong to the answer, so show them right after it.
    for warning in result.warnings:
        typer.echo(f"Warning: {warning}")
    typer.echo("\nEvidence lines:")
    for n, row in enumerate(result.lines, 1):
        typer.echo(f"[{n}] {format_line(row)}")


@app.command()
def create_owner():
    """Create the owner account, once. Asks for an email and a password."""
    # The password is only ever typed at the prompt: as an option it would end up in the
    # shell history and be visible to other users in the list of running programs.
    try:
        with closing(accounts.connect()) as con:
            if accounts.has_owner(con):
                raise accounts.AccountError("There is already an owner account.")
            email = accounts.normalize_email(typer.prompt("Email"))
            password = typer.prompt(
                f"Password (at least {accounts.MIN_PASSWORD} characters)",
                hide_input=True, confirmation_prompt="Same password again")
            accounts.create_owner(con, email, password)
    except accounts.AccountError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1) from e
    typer.echo(f"Owner account created for {email}.")


@app.command()
def create_project(name: str):
    """Create a project, to keep its logs apart. The owner becomes its admin."""
    try:
        with closing(accounts.connect()) as con:
            accounts.create_project(con, name)
    except accounts.AccountError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1) from e
    typer.echo(f'Project "{name}" created. Load logs with `logsleuth ingest --project {name}`.')


@contextmanager
def _accounts():
    """The accounts file, for a command. Problems are shown as a message."""
    try:
        with closing(accounts.connect()) as con:
            yield con
    except accounts.AccountError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1) from e


@app.command()
def create_token(name: str, project: Project = store.DEFAULT_PROJECT):
    """Create an ingest token: it lets a program send logs to one project, and never read."""
    with _accounts() as con, accounts.transaction(con):
        token, secret = accounts.create_token(con, project, name)
        audit.record(con, audit.TERMINAL, "create_token", project, f"{name} ({token.token_id})")
    typer.echo(f'Token "{name}" for project "{project}". It is shown only now, so save it:\n'
               f"{secret}")


@app.command()
def tokens(project: Project = store.DEFAULT_PROJECT):
    """List a project's ingest tokens."""
    with _accounts() as con:
        for token, created_at in accounts.list_tokens(con, project):
            typer.echo(f"{token.token_id}  {created_at}  {token.name}")


@app.command()
def revoke_token(token_id: str, project: Project = store.DEFAULT_PROJECT):
    """Stop an ingest token from working, at once."""
    with _accounts() as con, accounts.transaction(con):
        token = accounts.revoke_token(con, project, token_id)
        audit.record(con, audit.TERMINAL, "revoke_token", project, f"{token.name} ({token_id})")
    typer.echo(f'Token "{token.name}" no longer works.')


@app.command("audit")
def audit_command(project: Annotated[str | None, typer.Option(
                      help="Only this project. Everything if left out.")] = None,
                  limit: Annotated[int, typer.Option(min=1)] = 50):
    """Show who signed in, asked, uploaded or changed access, newest first."""
    with _accounts() as con:
        for e in audit.recent(con, project, limit):
            typer.echo(f"{e.at}  {e.actor}  {e.action}  {e.project or '-'}  {e.detail}".rstrip())


@app.command("migrate")
def migrate_command():
    """Move a database made before projects existed into the project "default"."""
    try:
        result = migrate.migrate()
    except migrate.MigrationError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1) from e
    if result is None:
        typer.echo("Nothing to do: this database already has projects.")
        return
    typer.echo(f"{result.lines} lines are now in the project \"{store.DEFAULT_PROJECT}\".")
    typer.echo(f"Backup: {result.backup}\nIt holds the same logs, so delete it once everything "
               "looks right.")
