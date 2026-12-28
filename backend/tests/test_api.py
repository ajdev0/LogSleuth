import pytest
from fastapi.testclient import TestClient

from logsleuth import accounts, auth, store
from logsleuth.api import app
from tests.test_store import rec


def signed_in(client):
    """The client, signed in as the owner."""
    con = accounts.connect()
    accounts.create_owner(con, "owner@example.com", "made up words for tests")
    token = accounts.start_session(
        con, accounts.check_login(con, "owner@example.com", "made up words for tests"))
    con.close()
    client.cookies.set(auth.COOKIE, token)
    client.headers[auth.CSRF_HEADER] = accounts.csrf_token(token)
    return client


@pytest.fixture
def client(tmp_path, monkeypatch):
    db = str(tmp_path / "api.duckdb")
    con = store.connect(db)
    store.insert_records(con, "default", [rec("DB timeout"), rec("all good", "INFO")], "run1")
    store.record_run(con, "default", "run1", ["app.log"], 2, {"email": 3})
    con.close()
    monkeypatch.setenv("LOGSLEUTH_DB", db)
    monkeypatch.delenv("LOGSLEUTH_ACCOUNTS_DB", raising=False)
    return signed_in(TestClient(app))


def test_logs_filtering(client):
    r = client.get("/projects/default/logs", params={"q": "timeout"})
    assert r.status_code == 200
    assert [x["message"] for x in r.json()] == ["DB timeout"]


def test_limit_is_capped(client):
    assert client.get("/projects/default/logs", params={"limit": 10_000}).status_code == 422


def test_runs_show_pii_counts(client):
    run = client.get("/projects/default/runs").json()[0]
    assert run["run_id"] == "run1" and run["pii_counts"] == {"email": 3}

def test_trace(client):
    r = client.get("/projects/default/trace/r-1")
    assert r.status_code == 200
    assert len(r.json()) == 2


def test_trace_unknown_id_is_404(client):
    assert client.get("/projects/default/trace/r-nope").status_code == 404


def test_trace_rejects_unsafe_ids(client):
    assert client.get("/projects/default/trace/bad%20id!").status_code == 422


def test_issues(client):
    issues = client.get("/projects/default/issues").json()
    assert issues[0]["template"] == "DB timeout"
    assert issues[0]["services"] == ["api"]

import httpx

from logsleuth import ask as ask_module


def fake_ai(monkeypatch, reply="Root cause [1]"):
    """Replace both models so tests never need Ollama."""
    monkeypatch.setattr(ask_module.embed, "embed", lambda texts: [[1.0, 0.0]] * len(texts))
    monkeypatch.setattr(ask_module.llm, "chat", lambda messages: reply)


def test_ask_returns_answer_and_evidence(client, monkeypatch):
    fake_ai(monkeypatch)
    r = client.post("/projects/default/ask", json={"question": "Why did it fail?"})
    assert r.status_code == 200
    body = r.json()
    assert body["answer"] == "Root cause [1]"
    assert body["evidence"][0]["message"] == "DB timeout"


def test_ask_blocks_raw_pii_in_question(client, monkeypatch):
    fake_ai(monkeypatch)
    r = client.post("/projects/default/ask", json={"question": "Was ali@example.com affected?"})
    assert r.status_code == 422
    assert "Blocked" in r.json()["detail"]


def test_ask_reports_model_unavailable(client, monkeypatch):
    fake_ai(monkeypatch)

    def model_down(messages):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(ask_module.llm, "chat", model_down)
    assert client.post("/projects/default/ask", json={"question": "Why?"}).status_code == 503


def test_ask_rejects_empty_question(client):
    assert client.post("/projects/default/ask", json={"question": ""}).status_code == 422


def test_flags_endpoint(client):
    r = client.get("/projects/default/flags")
    assert r.status_code == 200
    assert r.json() == []  # the fixture has no injection lines


def sse_events(text: str) -> list[dict]:
    import json
    return [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: ")]


def test_ask_stream_sends_evidence_tokens_then_final(client, monkeypatch):
    fake_ai(monkeypatch)
    monkeypatch.setattr(ask_module.llm, "chat_stream", lambda m: iter(["Root ", "cause [1]"]))
    r = client.post("/projects/default/ask/stream", json={"question": "Why did it fail?"})
    events = sse_events(r.text)
    assert [e["type"] for e in events] == ["evidence", "token", "token", "final"]
    assert events[-1]["answer"] == "Root cause [1]"


def test_ask_stream_stops_and_withholds_injection(client, monkeypatch):
    fake_ai(monkeypatch)
    dump = [f"<email:{i:010x}> " for i in range(10)]
    monkeypatch.setattr(ask_module.llm, "chat_stream", lambda m: iter(dump))
    events = sse_events(client.post("/projects/default/ask/stream", json={"question": "Why?"}).text)
    tokens = [e for e in events if e["type"] == "token"]
    assert len(tokens) <= 5          # streaming stopped early
    assert "withheld" in events[-1]["answer"]


def test_overview_stream_sends_evidence_then_one_rendered_final(client, monkeypatch):
    sent = {}

    def chat(messages, schema=None):
        sent["schema"] = schema
        return '{"problems": [{"number": 1, "cause": "The database is slow.", "citations": [1]}]}'

    monkeypatch.setattr(ask_module.llm, "chat", chat)
    r = client.post("/projects/default/ask/stream", json={"question": "What are the most frequent errors?"})
    events = sse_events(r.text)
    assert [e["type"] for e in events] == ["evidence", "final"]  # JSON isn't streamed
    assert sent["schema"] is ask_module.OVERVIEW_SCHEMA
    assert "Likely cause: The database is slow. [1]" in events[-1]["answer"]


def test_focused_stream_sends_evidence_then_one_rendered_final(client, monkeypatch):
    monkeypatch.setattr(ask_module, "choose_kind", lambda question, best: "focused")
    monkeypatch.setattr(ask_module.embed, "embed", lambda texts: [[1.0, 0.0]] * len(texts))
    monkeypatch.setattr(ask_module.llm, "chat",
                        lambda messages, schema=None: '{"explanation": "Slow DB.", "citations": [1]}')
    events = sse_events(client.post("/projects/default/ask/stream", json={"question": "Why is the DB slow?"}).text)
    assert [e["type"] for e in events] == ["evidence", "final"]
    assert "Slow DB. [1]" in events[-1]["answer"]
