import hashlib
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from logsleuth import accounts, auth
from logsleuth.api import app

EMAIL, GOOD = "owner@example.com", "made up words for tests"


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "accounts.db"
    monkeypatch.setenv("LOGSLEUTH_ACCOUNTS_DB", str(path))
    monkeypatch.delenv("LOGSLEUTH_BEHIND_PROXY", raising=False)
    monkeypatch.setattr(auth, "throttle", auth.Throttle())
    con = accounts.connect(path)
    accounts.create_owner(con, EMAIL, GOOD)
    yield con
    con.close()


@pytest.fixture
def client(db):
    return TestClient(app, base_url="http://localhost")


def login(client, email=EMAIL, password=GOOD, **kw):
    return client.post("/auth/login", json={"email": email, "password": password}, **kw)


def test_login_and_logout(client, db):
    assert client.get("/auth/session").json()["email"] is None
    r = login(client, "Owner@Example.com")
    assert r.status_code == 200 and r.json()["is_owner"] is True
    assert client.get("/auth/session").json() == r.json()
    token = client.cookies[auth.COOKIE]
    out = client.post("/auth/logout", headers={auth.CSRF_HEADER: r.json()["csrf_token"]})
    assert out.status_code == 204 and auth.COOKIE not in client.cookies
    client.cookies.set(auth.COOKIE, token)  # a kept copy of the cookie is useless
    assert client.get("/auth/session").json()["email"] is None


def test_cookie_is_protected_and_needs_https_except_on_this_computer(db):
    for url, secure in (("http://localhost:8080", False), ("http://192.168.1.5:8080", True),
                        ("https://logs.example.com", True),
                        ("http://localhost.example.com", True)):
        cookie = login(TestClient(app, base_url=url)).headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=strict" in cookie and "path=/" in cookie
        assert ("secure" in cookie) == secure, url


def test_unknown_email_and_wrong_password_look_the_same(client, monkeypatch):
    checked = []
    real = accounts.verify_password
    monkeypatch.setattr(accounts, "verify_password",
                        lambda h, p: checked.append(h) or real(h, p))
    answers = [login(client, e, p) for e, p in
               ((EMAIL, "x" * 20), ("nobody@example.com", GOOD), ("not an email", GOOD))]
    assert {(r.status_code, r.text) for r in answers} == {(401, answers[0].text)}
    assert len(checked) == 3  # the slow check runs every time
    assert "set-cookie" not in answers[0].headers


def test_changes_need_the_csrf_header(client):
    csrf = login(client).json()["csrf_token"]
    for headers in ({}, {auth.CSRF_HEADER: "wrong"}, {auth.CSRF_HEADER: "é".encode()}):
        assert client.post("/auth/logout", headers=headers).status_code == 403
    assert client.get("/auth/session").json()["email"] == EMAIL  # still signed in
    assert client.post("/auth/logout", headers={auth.CSRF_HEADER: csrf}).status_code == 204
    assert client.post("/auth/logout", headers={auth.CSRF_HEADER: csrf}).status_code == 401


def test_a_form_on_another_site_cannot_log_in(client):
    body = f'{{"email": "{EMAIL}", "password": "{GOOD}"}}'
    r = client.post("/auth/login", content=body, headers={"content-type": "text/plain"})
    assert r.status_code == 422


def test_only_a_hash_of_the_token_is_stored(client, db):
    csrf = login(client).json()["csrf_token"]
    token = client.cookies[auth.COOKIE]
    stored = str(db.execute("SELECT * FROM sessions").fetchall())
    assert hashlib.sha256(token.encode()).hexdigest() in stored
    assert token not in stored and csrf not in stored


def test_logging_in_again_replaces_the_session(client, db):
    login(client)
    first = client.cookies[auth.COOKIE]
    login(client)
    assert client.cookies[auth.COOKIE] != first
    assert db.execute("SELECT count(*) FROM sessions").fetchone()[0] == 1


@pytest.mark.parametrize("step, signed_in", [
    (accounts.IDLE_SECONDS - 60, True), (accounts.IDLE_SECONDS + 1, False)])
def test_session_ends_when_unused(client, monkeypatch, step, signed_in):
    login(client)
    now = accounts.time.time()
    monkeypatch.setattr(accounts.time, "time", lambda: now + step)
    assert (client.get("/auth/session").json()["email"] is not None) == signed_in


def test_session_ends_after_a_week_even_when_used(client, monkeypatch):
    login(client)
    start = accounts.time.time()
    for hours in range(0, 7 * 24, 6):
        monkeypatch.setattr(accounts.time, "time", lambda h=hours: start + h * 3600)
        assert client.get("/auth/session").json()["email"] == EMAIL, hours
    monkeypatch.setattr(accounts.time, "time", lambda: start + 7 * 24 * 3600 + 1)
    assert client.get("/auth/session").json()["email"] is None


def test_deleting_a_user_ends_their_sessions(client, db):
    login(client)
    db.execute("DELETE FROM users")
    assert db.execute("SELECT count(*) FROM sessions").fetchone()[0] == 0
    assert client.get("/auth/session").json() == {
        "email": None, "is_owner": False, "csrf_token": None, "projects": [],
        "needs_owner": True}


def test_wrong_passwords_have_to_wait(client, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(auth.time, "monotonic", lambda: now[0])
    assert [login(client, password="wrong").status_code for _ in range(6)] == [401] * 5 + [429]
    r = login(client)  # the right password has to wait too
    assert r.status_code == 429 and r.headers["retry-after"] == "30"
    assert login(client, "other@example.com").status_code == 401  # other accounts don't
    now[0] += 30
    assert login(client, password="wrong").status_code == 401
    assert login(client).headers["retry-after"] == "60"  # twice as long
    now[0] += 60
    assert login(client).status_code == 200
    assert login(client, password="wrong").status_code == 401  # a login clears the count


def test_one_address_cannot_try_many_accounts(client):
    codes = [login(client, f"user{i}@example.com").status_code for i in range(21)]
    assert codes == [401] * 20 + [429]


def test_tries_sent_at_once_are_limited_and_memory_is_bounded(monkeypatch):
    t = auth.Throttle()
    with ThreadPoolExecutor(20) as pool:
        waits = list(pool.map(lambda _: t.start("1.2.3.4", EMAIL), range(100)))
    assert waits.count(0) == t.FREE
    monkeypatch.setattr(auth.Throttle, "MAX_ENTRIES", 50)
    for i in range(200):
        t.start(f"10.0.0.{i}", EMAIL)
    assert len(t._tries) <= 50


def test_address_header_counts_only_behind_our_proxy(client, monkeypatch):
    def tries():
        return [login(client, password="wrong", headers={"X-Real-IP": f"10.0.0.{i}"}).status_code
                for i in range(6)]
    assert tries()[-1] == 429  # faking addresses doesn't help
    monkeypatch.setenv("LOGSLEUTH_BEHIND_PROXY", "1")
    assert tries() == [401] * 6


@pytest.mark.parametrize("version", [1, 2])
def test_an_accounts_file_from_an_earlier_version_is_upgraded(tmp_path, version):
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.executescript("".join(accounts.UPGRADES[:version]) + f"PRAGMA user_version = {version};")
    con.execute("INSERT INTO users (user_id, email, password_hash, is_owner) VALUES "
                "('u1', ?, ?, 1)", [EMAIL, accounts.hash_password(GOOD)])
    con.commit()
    con.close()
    with ThreadPoolExecutor(4) as pool:  # opened by several requests at once
        for con in pool.map(lambda _: accounts.connect(path).close(), range(4)):
            pass
    con = accounts.connect(path)
    user = accounts.check_login(con, EMAIL, GOOD)
    assert accounts.start_session(con, user)
    assert accounts.projects_of(con, user) == [("default", "admin")]
    con.close()


def test_every_endpoint_needs_a_login(client, tmp_path, monkeypatch):
    # No log database exists here, so a 401 also shows that the check comes first.
    monkeypatch.setenv("LOGSLEUTH_DB", str(tmp_path / "missing.duckdb"))
    found = [(method, path) for path, methods in app.openapi()["paths"].items()
             for method in methods]
    assert {"/projects/{project}/logs", "/projects/{project}/ask", "/auth/logout"} <= {path for _, path in found}
    for method, path in found:
        r = client.request(method, path.replace("{request_id}", "r-1").replace("{project}", "default"), json={"question": "Why?"})
        assert (r.status_code == 401) == (path not in auth.OPEN), (method, path, r.status_code)
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


def test_asking_needs_the_csrf_header(client):
    login(client)
    for path in ("/projects/default/ask", "/projects/default/ask/stream"):
        assert client.post(path, json={"question": "Why did it fail?"}).status_code == 403
