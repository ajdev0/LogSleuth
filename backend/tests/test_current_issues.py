import pytest

from logsleuth import issues, store
from logsleuth.issues import build_issues, current_issues
from tests.test_store import rec


@pytest.fixture
def groupings(monkeypatch):
    """Counts how often issues are really grouped."""
    calls = []
    monkeypatch.setattr(issues, "_remembered", {})
    monkeypatch.setattr(issues, "build_issues", lambda rows: calls.append(1) or build_issues(rows))
    return calls


def ingest(path, *messages, run="run1", finished=True):
    con = store.connect(str(path))
    store.insert_records(con, "default", [rec(m) for m in messages], run)
    if finished:
        store.record_run(con, "default", run, ["app.log"], len(messages), {})
    con.close()


def read(path):
    """Like an API request: its own read-only connection each time."""
    con = store.connect(str(path), read_only=True)
    try:
        return current_issues(con, "default")
    finally:
        con.close()


def test_issues_are_grouped_once_until_logs_change(tmp_path, groupings):
    db = tmp_path / "a.duckdb"
    ingest(db, "DB timeout")
    assert read(db) == read(db) and len(groupings) == 1

    ingest(db, "Disk full on node", run="run2")
    assert len(read(db)) == 2

    ingest(db, "Queue is stuck again", run="run3", finished=False)  # an ingest cut short
    assert len(read(db)) == 3 and len(groupings) == 3


def test_a_rebuilt_or_different_database_is_never_mixed_up(tmp_path, groupings):
    db, other = tmp_path / "a.duckdb", tmp_path / "b.duckdb"
    ingest(db, "DB timeout")
    ingest(other, "Disk full")  # same line count and run ID, another file
    assert read(db)[0].template == "DB timeout"
    assert read(other)[0].template == "Disk full"

    other.unlink()
    ingest(other, "Queue stuck", run="run2")  # same path and line count, new run
    assert read(other)[0].template == "Queue stuck"


def test_in_memory_databases_are_not_remembered(groupings):
    for message in ("DB timeout", "Disk full"):
        con = store.connect(":memory:")
        store.insert_records(con, "default", [rec(message)], "run1")
        assert current_issues(con, "default")[0].template == message


def test_what_one_question_adds_does_not_reach_the_next(tmp_path, groupings):
    ingest(tmp_path / "a.duckdb", "DB timeout", "Disk full")
    first, second = read(tmp_path / "a.duckdb")
    first.phase = "background"
    first.also_seen_in.append(second)
    again = read(tmp_path / "a.duckdb")
    assert len(groupings) == 1
    assert all(i.phase == "" and i.also_seen_in == [] for i in again)
