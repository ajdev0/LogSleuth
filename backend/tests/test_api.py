import pytest
from fastapi.testclient import TestClient

from logsleuth import store
from logsleuth.api import app
from tests.test_store import rec


@pytest.fixture
def client(tmp_path, monkeypatch):
    db = str(tmp_path / "api.duckdb")
    con = store.connect(db)
    store.insert_records(con, [rec("DB timeout"), rec("all good", "INFO")], "run1")
    store.record_run(con, "run1", ["app.log"], 2, {"email": 3})
    con.close()
    monkeypatch.setenv("LOGSLEUTH_DB", db)
    return TestClient(app)


def test_logs_filtering(client):
    r = client.get("/logs", params={"q": "timeout"})
    assert r.status_code == 200
    assert [x["message"] for x in r.json()] == ["DB timeout"]


def test_limit_is_capped(client):
    assert client.get("/logs", params={"limit": 10_000}).status_code == 422


def test_runs_show_pii_counts(client):
    run = client.get("/runs").json()[0]
    assert run["run_id"] == "run1" and run["pii_counts"] == {"email": 3}