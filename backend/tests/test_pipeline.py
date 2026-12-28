from itertools import count

import pytest
from typer.testing import CliRunner

from logsleuth import store
from logsleuth.cli import app
from logsleuth.pipeline import CHUNK, Pipeline
from logsleuth.redactor import Redactor

KEY = b"test-key-0123456789abcdef"


def line(i):
    return f'{{"msg":"request {i} from user{i % 7}@example.com","ip":"37.144.103.{i % 250}"}}\n'


def run(workers, lines):
    redactor = Redactor(KEY)
    with Pipeline(redactor, workers) as pipeline:
        return list(pipeline.run(lines, "app.log")), redactor.counts


def test_workers_give_the_same_records_order_and_counts():
    lines = [line(i) for i in range(CHUNK * 5 + 3)]  # the last chunk is a partial one
    records, counts = run(1, lines)
    assert run(2, lines) == (records, counts)
    assert len(records) == counts["email"] == counts["ip"] == len(lines)
    assert "example.com" not in "".join(r.raw + r.message for r in records)


def test_reading_waits_for_the_workers():
    """An endless file must not pile up in memory."""
    read = count()
    with Pipeline(Redactor(KEY), 2) as pipeline:
        records = pipeline.run((line(next(read)) for _ in count()), "app.log")
        next(records)
        assert next(read) <= CHUNK * 4


def test_an_error_in_a_worker_stops_the_ingest():
    with pytest.raises(AttributeError):
        run(2, [None])


def test_workers_option(tmp_path, monkeypatch):
    for name, start in (("a.log", 0), ("b.log", 1500)):  # different content: not duplicates
        (tmp_path / name).write_text("".join(line(start + i) for i in range(1500)))
    monkeypatch.setenv("LOGSLEUTH_DB", str(tmp_path / "t.duckdb"))
    monkeypatch.setenv("LOGSLEUTH_HMAC_KEY", KEY.decode())
    result = CliRunner().invoke(app, ["ingest", str(tmp_path), "--workers", "2"])
    assert result.exit_code == 0, result.output
    con = store.connect(str(tmp_path / "t.duckdb"))
    assert con.execute("SELECT source, count(*) FROM logs GROUP BY 1 ORDER BY 1").fetchall() == [
        ("a.log", 1500), ("b.log", 1500)]
    assert store.list_runs(con, "default")[0]["pii_counts"] == {"email": 3000, "ip": 3000}
    assert CliRunner().invoke(app, ["ingest", str(tmp_path), "--workers", "0"]).exit_code == 2
