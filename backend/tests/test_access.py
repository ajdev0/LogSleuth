"""Roles: the rules themselves, and that every endpoint follows them."""
import pytest
from fastapi.testclient import TestClient

from logsleuth import accounts, auth, store
from logsleuth.access import Action, can
from logsleuth.api import app
from tests.test_store import rec

READ_ONLY = {Action.READ, Action.ASK}
IN_PROJECT = READ_ONLY | {Action.UPLOAD, Action.MANAGE_PROJECT, Action.MANAGE_PEOPLE}
OWNER_ANYWHERE = {Action.MANAGE_PEOPLE, Action.CREATE_PROJECT, Action.CREATE_ACCOUNT}


@pytest.fixture
def con(tmp_path, monkeypatch):
    """Projects "shop" and "bank". admin and member have a role in shop only."""
    monkeypatch.setenv("LOGSLEUTH_DB", str(tmp_path / "logs.duckdb"))
    monkeypatch.delenv("LOGSLEUTH_ACCOUNTS_DB", raising=False)
    con = accounts.connect()
    accounts.create_project(con, "shop")
    accounts.create_project(con, "bank")
    for name in ("owner", "admin", "member", "nobody"):
        con.execute("INSERT INTO users (user_id, email, password_hash, is_owner) VALUES "
                    "(?, ?, 'x', ?)", [name, f"{name}@example.com", name == "owner"])
    con.execute("INSERT INTO memberships VALUES ('admin', 'shop', 'admin'), "
                "('member', 'shop', 'member')")
    yield con
    con.close()


def user(name):
    return accounts.User(name, f"{name}@example.com", name == "owner")


@pytest.mark.parametrize("name, project, allowed", [
    ("admin", "shop", IN_PROJECT), ("admin", "bank", set()), ("admin", None, set()),
    ("member", "shop", READ_ONLY), ("member", "bank", set()),
    ("nobody", "shop", set()), ("nobody", "missing", set()),
    ("owner", "shop", OWNER_ANYWHERE), ("owner", None, OWNER_ANYWHERE),
])
def test_the_rules(con, name, project, allowed):
    assert {a for a in Action if can(con, user(name), a, project)} == allowed


def test_the_owner_reads_a_project_only_after_being_added(con):
    assert not can(con, user("owner"), Action.READ, "shop")
    con.execute("INSERT INTO memberships VALUES ('owner', 'shop', 'member')")
    assert can(con, user("owner"), Action.READ, "shop")
    accounts.create_project(con, "new")  # its creator runs it
    assert can(con, user("owner"), Action.READ, "new")


def client_for(con, name):
    token = accounts.start_session(con, user(name))
    return TestClient(app, cookies={auth.COOKIE: token},
                      headers={auth.CSRF_HEADER: accounts.csrf_token(token)})


def test_every_project_endpoint_refuses_people_without_a_role(con):
    # There is no log database, so a 404 also shows that nothing was read first.
    paths = {p: methods for p, methods in app.openapi()["paths"].items() if "{project}" in p}
    assert len(paths) >= 7
    for path, methods in paths.items():
        for method in methods:
            answers = [client_for(con, name).request(
                method, path.format(project=project, request_id="r-1"), json={"question": "Why?"})
                for name, project in (("member", "bank"), ("member", "missing"),
                                      ("nobody", "shop"), ("owner", "shop"))]
            assert {r.status_code for r in answers} == {404}, path
            assert len({r.text for r in answers}) == 1  # existing and missing look the same


def test_no_endpoint_with_logs_is_outside_a_project():
    outside = {p for p in app.openapi()["paths"] if not p.startswith("/projects/{project}/")}
    assert outside == {"/health", "/auth/session", "/auth/login", "/auth/logout"}


def test_people_see_their_own_projects_and_only_those_logs(con):
    logs = store.connect()
    for project in ("shop", "bank"):
        store.insert_records(logs, project, [rec(f"seen by {project}")], "run1")
    logs.close()
    client = client_for(con, "member")
    assert client.get("/auth/session").json()["projects"] == [{"name": "shop", "role": "member"}]
    assert [x["message"] for x in client.get("/projects/shop/logs").json()] == ["seen by shop"]
    con.execute("DELETE FROM memberships WHERE user_id = 'member'")
    assert client.get("/projects/shop/logs").status_code == 404  # at once, in the same session
