"""The audit log and ingest tokens."""
import sqlite3
from contextlib import closing

import pytest
from typer.testing import CliRunner

from logsleuth import accounts, api, audit, auth
from logsleuth.access import Action, can
from logsleuth.api import app
from logsleuth.ask import Answer
from logsleuth.cli import app as cli
from tests.test_auth import EMAIL, GOOD, client, db, login  # noqa: F401 (fixtures)

QUESTION = "Why did checkout fail for ali@example.com?"


@pytest.fixture
def run(tmp_path, monkeypatch, db):  # noqa: F811
    monkeypatch.setenv("LOGSLEUTH_DB", str(tmp_path / "logs.duckdb"))
    monkeypatch.setenv("LOGSLEUTH_HMAC_KEY", "test-key-not-a-secret-0123")
    return lambda *args: CliRunner().invoke(cli, [str(a) for a in args])


def entries(con, project=None):
    return [(e.actor, e.action, e.project, e.detail) for e in audit.recent(con, project)][::-1]


def test_signing_in_and_out_is_recorded(client, db):  # noqa: F811
    login(client, password="wrong")
    login(client, "my-password-by-mistake")
    csrf = login(client).json()["csrf_token"]
    client.post("/auth/logout", headers={"X-CSRF-Token": csrf})
    assert entries(db) == [("terminal", "create_owner", None, EMAIL),
                           (EMAIL, "login_failed", None, ""),
                           ("unknown account", "login_failed", None, ""),
                           (EMAIL, "login", None, ""), (EMAIL, "logout", None, "")]


@pytest.mark.parametrize("path", ["/ask", "/ask/stream"])
def test_a_question_is_recorded_masked_and_before_it_is_answered(client, db, run, monkeypatch,  # noqa: F811
                                                                 path):
    run("ingest", __file__)  # any text file will do
    seen = []

    def stop(*_):
        with closing(accounts.connect()) as con:  # its own: this runs in another thread
            seen.append(entries(con)[-1])
        raise api.PromptBlocked("stopped here")
    monkeypatch.setattr(api, "answer", stop)
    monkeypatch.setattr(api, "prepare", stop)
    headers = {"X-CSRF-Token": login(client).json()["csrf_token"]}
    url = f"/projects/default{path}"
    assert client.post(url, json={"question": QUESTION}, headers=headers).status_code == 422
    assert seen == [(EMAIL, "ask", "default", "Why did checkout fail for <email>?")]

    def broken(*_):
        raise sqlite3.OperationalError("disk full")
    monkeypatch.setattr(audit, "record", broken)
    with pytest.raises(sqlite3.OperationalError):
        client.post(url, json={"question": QUESTION}, headers=headers)
    assert len(seen) == 1  # it can't be recorded, so it isn't answered


def test_commands_are_recorded(db, run, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr("logsleuth.cli.answer", lambda *_: Answer("ok", []))
    log = tmp_path / "ali@example.com.log"
    log.write_text("2026-12-01T14:30:00Z ERROR api boom\n")
    run("create-project", "shop")
    run("ingest", log, "--project", "shop")
    run("ingest", log, "--project", "shop")  # skipped, so not an upload
    run("ask", QUESTION, "--project", "shop")
    *_, created, upload, asked = entries(db)
    assert created == ("terminal", "create_project", "shop", "")
    assert upload[:3] == ("terminal", "upload", "shop") and "ali@" not in upload[3]
    assert "1 lines, sha256 " in upload[3]
    assert asked == ("terminal", "ask", "shop", "Why did checkout fail for <email>?")
    shown = run("audit", "--project", "shop").output
    assert "upload  shop" in shown and "create_owner" not in shown
    assert "create_owner" in run("audit").output


def test_a_file_that_cannot_be_recorded_is_not_stored(run, tmp_path, monkeypatch):
    log = tmp_path / "a.log"
    log.write_text("2026-12-01T14:30:00Z ERROR api boom\n")

    def broken(*_):
        raise sqlite3.OperationalError("disk full")
    with monkeypatch.context() as m:
        m.setattr(audit, "record", broken)
        assert run("ingest", log).exit_code != 0
    assert "boom" not in run("search").output
    assert "a.log: 1 lines" in run("ingest", log).output  # and it can be loaded afterwards


def test_entries_cannot_be_changed_or_deleted(db):  # noqa: F811
    for sql in ("DELETE FROM audit_log", "UPDATE audit_log SET actor = 'x'"):
        with pytest.raises(sqlite3.IntegrityError, match="cannot be"):
            db.execute(sql)
    db.execute("DELETE FROM users")
    assert entries(db) == [("terminal", "create_owner", None, EMAIL)]  # outlives the account


def test_an_entry_stays_on_one_line_without_terminal_codes():
    assert audit.mask("Why?\n2026  x\x1b[2J\r\u202ebad") == "Why? 2026 x [2J bad"


def test_token_is_shown_once_and_stored_as_a_hash(db, run, tmp_path):  # noqa: F811
    run("create-project", "shop")
    secret = run("create-token", "vector prod", "--project", "shop").output.splitlines()[-1]
    token = accounts.find_token(db, secret)
    assert secret.startswith("lsi_") and token.project == "shop"
    assert secret not in "\n".join(db.iterdump()) + run("tokens", "--project", "shop").output
    assert run("revoke-token", token.token_id).exit_code == 1  # it's not default's token
    assert accounts.find_token(db, secret)
    assert run("revoke-token", token.token_id, "--project", "shop").exit_code == 0
    assert accounts.find_token(db, secret) is None
    assert [e[1:] for e in entries(db, "shop")[1:]] == [
        (action, "shop", f"vector prod ({token.token_id})")
        for action in ("create_token", "revoke_token")]


def test_token_may_only_upload_to_its_project(db):  # noqa: F811
    accounts.create_project(db, "shop")
    token, _ = accounts.create_token(db, "shop", "vector")
    allowed = {(a, p) for a in Action for p in ("shop", "default", None) if can(db, token, a, p)}
    assert allowed == {(Action.UPLOAD, "shop")}


def test_token_does_not_open_any_endpoint(client, db):  # noqa: F811
    _, secret = accounts.create_token(db, "default", "vector")
    client.cookies.set(auth.COOKIE, secret)
    for path, methods in app.openapi()["paths"].items():
        if path in ("/health", "/auth/login", "/auth/session"):
            continue
        for method in methods:
            r = client.request(method, path.format(project="default", request_id="r-1"),
                               headers={"Authorization": f"Bearer {secret}"})
            assert r.status_code == 401, path


def test_an_existing_accounts_file_gains_the_new_tables(tmp_path):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as old:
        for script in accounts.UPGRADES[:3]:
            old.executescript(script)
        old.execute("PRAGMA user_version = 3")
        old.execute("INSERT INTO users (user_id, email, password_hash) VALUES ('u', 'a@b.co', 'x')")
    old.close()
    con = accounts.connect(path)
    assert accounts.has_account(con, "a@b.co") and audit.recent(con) == []
    con.close()
