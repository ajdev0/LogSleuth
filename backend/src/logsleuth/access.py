"""Who may do what. `can()` makes every decision, so the rules are in one place.

Everything else asks it and never looks at roles itself. A policy engine such as
Cedar or OPA could replace the table below without changing any caller.
"""
from __future__ import annotations

import sqlite3
from enum import StrEnum

from logsleuth.accounts import IngestToken, User


class Action(StrEnum):
    READ = "read"  # logs, issues and the Privacy Report
    ASK = "ask"
    UPLOAD = "upload"
    MANAGE_PROJECT = "manage_project"  # ingest tokens, retention, deleting data
    MANAGE_PEOPLE = "manage_people"
    CREATE_PROJECT = "create_project"
    CREATE_ACCOUNT = "create_account"


ROLES = {
    "admin": {Action.READ, Action.ASK, Action.UPLOAD, Action.MANAGE_PROJECT,
              Action.MANAGE_PEOPLE},
    "member": {Action.READ, Action.ASK},
}
# In every project, also without a role there. Reading is left out on purpose: the owner
# has to add themselves to a project first.
OWNER = {Action.MANAGE_PEOPLE, Action.CREATE_PROJECT, Action.CREATE_ACCOUNT}


def can(con: sqlite3.Connection, user: User | IngestToken, action: Action,
        project: str | None = None) -> bool:
    """Whether the user may do this, in this project. Anything not allowed above is refused.

    Asked again for every request, so a removed role stops working at once.
    """
    if isinstance(user, IngestToken):
        return action is Action.UPLOAD and project == user.project  # sends logs, never reads
    if user.is_owner and action in OWNER:
        return True
    row = con.execute("SELECT role FROM memberships WHERE user_id = ? AND project_id = ?",
                      [user.user_id, project]).fetchone()
    return row is not None and action in ROLES.get(row[0], ())
