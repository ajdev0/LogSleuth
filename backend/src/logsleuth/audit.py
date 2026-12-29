"""The audit log: who signed in, asked, uploaded or changed access, and in which project.

It is kept in accounts.db. Entries are written before the action finishes, so an action that
can't be recorded doesn't happen. The database refuses to change or delete entries.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from logsleuth.redactor import find_spans

TERMINAL = "terminal"  # commands don't ask who runs them


@dataclass(frozen=True)
class Entry:
    at: str
    actor: str
    action: str
    project: str | None
    detail: str


def mask(text: str) -> str:
    """Hide personal data that people type into questions or use in file names."""
    for start, end, kind in reversed(find_spans(text)):  # from the end, so positions stay valid
        text = f"{text[:start]}<{kind}>{text[end:]}"
    # One line without control characters: an entry can't imitate another one, or send
    # commands to the terminal that shows it.
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())


def record(con: sqlite3.Connection, actor: str, action: str, project: str | None = None,
           detail: str = "") -> None:
    """Add an entry. detail must be masked already if it contains anything a person wrote."""
    con.execute("INSERT INTO audit_log (actor, action, project_id, detail) VALUES (?, ?, ?, ?)",
                [actor, action, project, detail])


def recent(con: sqlite3.Connection, project: str | None = None, limit: int = 50) -> list[Entry]:
    """The newest entries first, of one project or of everything."""
    return [Entry(*row) for row in con.execute(
        "SELECT at, actor, action, project_id, detail FROM audit_log "
        "WHERE ?1 IS NULL OR project_id = ?1 ORDER BY entry_id DESC LIMIT ?2", (project, limit))]
