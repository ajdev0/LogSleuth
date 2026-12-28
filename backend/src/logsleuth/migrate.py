"""Move a database made before projects existed into the project "default".

Runs only when someone asks for it with `logsleuth migrate`. The file is copied first,
and the change itself happens completely or not at all.
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import duckdb

from logsleuth import store


class MigrationError(Exception):
    """A problem to show to the person. The database is unchanged."""


@dataclass(frozen=True)
class Migrated:
    lines: int
    backup: Path


def _open(path: Path) -> duckdb.DuckDBPyConnection:
    try:
        return duckdb.connect(str(path))
    except duckdb.IOException as e:
        raise MigrationError(f"{path} can't be opened. If an ingest or the web app is using "
                             f"it, try again when it is done.\n{e}") from e


def _counts(con, database: str = "") -> dict[str, int]:
    """Rows per table. Databases from before duplicate detection have no files table."""
    tables = [t for (t,) in con.execute(
        "SELECT table_name FROM duckdb_tables() WHERE table_name IN ('logs', 'runs', 'files') "
        "AND database_name = coalesce(nullif(?, ''), current_database())", [database]).fetchall()]
    prefix = f"{database}." if database else ""
    return {t: con.execute(f"SELECT count(*) FROM {prefix}{t}").fetchone()[0] for t in tables}


def _add_projects(con) -> None:
    for table in ("logs", "runs"):
        con.execute(f"ALTER TABLE {table} ADD COLUMN project_id VARCHAR "
                    f"DEFAULT '{store.DEFAULT_PROJECT}'")
        # From here on a row without a project is refused, not quietly put in the default one.
        con.execute(f"ALTER TABLE {table} ALTER COLUMN project_id DROP DEFAULT")
        con.execute(f"ALTER TABLE {table} ALTER COLUMN project_id SET NOT NULL")
    had_files = "files" in _counts(con)
    if had_files:  # its primary key changes, which needs a new table
        con.execute("ALTER TABLE files RENAME TO old_files")
    con.execute(store.SCHEMA)
    if had_files:
        con.execute("INSERT INTO files (project_id, sha256, name, run_id, lines, ingested_at) "
                    "SELECT ?, sha256, name, run_id, lines, ingested_at FROM old_files",
                    [store.DEFAULT_PROJECT])
        con.execute("DROP TABLE old_files")


def migrate(path: Path | None = None) -> Migrated | None:
    """Migrate the database. None if it already has projects."""
    path = path or Path(os.environ.get("LOGSLEUTH_DB", "logsleuth.duckdb"))
    if not path.exists():
        raise MigrationError(f"There is no database at {path}.")
    con = _open(path)
    try:
        if not store.needs_migration(con):
            return None
        con.execute("CHECKPOINT")  # so the file alone holds everything
    finally:
        con.close()

    # Closed before copying: on Mac and Linux, closing a copy's handle would drop DuckDB's lock.
    backup = path.with_name(f"{path.stem}.before-projects-{datetime.now():%Y%m%d-%H%M%S}.duckdb")
    try:
        shutil.copy2(path, backup)
    except OSError as e:
        backup.unlink(missing_ok=True)
        raise MigrationError(f"The backup could not be made, so nothing was changed.\n{e}") from e

    con = _open(path)
    try:
        con.execute(f"ATTACH '{str(backup).replace("'", "''")}' AS backup (READ_ONLY)")
        with store.transaction(con):
            _add_projects(con)
            before, after = _counts(con, "backup"), _counts(con)
            if any(after[table] != n for table, n in before.items()):
                raise MigrationError("The logs changed while they were being backed up, so "
                                     f"nothing was migrated. Try again. Unused backup: {backup}")
        return Migrated(lines=after["logs"], backup=backup)
    finally:
        con.close()
