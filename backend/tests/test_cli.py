import duckdb
from typer.testing import CliRunner

from logsleuth.cli import app

runner = CliRunner()
KEY = "test-key-0123456789abcdef"


def test_ingest_stores_only_redacted_data(tmp_path, monkeypatch):
    (tmp_path / "app.log").write_text(
        "2026-12-01T14:30:00+00:00 ERROR gateway failed "
        "user=ali@example.com ip=37.144.103.224\n")
    db = tmp_path / "test.duckdb"
    monkeypatch.setenv("LOGSLEUTH_DB", str(db))
    monkeypatch.setenv("LOGSLEUTH_HMAC_KEY", KEY)

    result = runner.invoke(app, ["ingest", str(tmp_path)])
    assert result.exit_code == 0, result.output

    con = duckdb.connect(str(db))
    everything = " ".join(str(v) for row in con.execute("SELECT * FROM logs").fetchall()
                          for v in row)
    assert "ali@example.com" not in everything
    assert "37.144.103.224" not in everything
    assert "<email:" in everything
    assert con.execute("SELECT lines FROM runs").fetchone()[0] == 1


def test_ingest_refuses_to_run_without_key(tmp_path, monkeypatch):
    monkeypatch.delenv("LOGSLEUTH_HMAC_KEY", raising=False)
    monkeypatch.setenv("LOGSLEUTH_DB", str(tmp_path / "x.duckdb"))
    result = runner.invoke(app, ["ingest", str(tmp_path)])
    assert result.exit_code != 0

def test_issues_command(tmp_path, monkeypatch):
    (tmp_path / "app.log").write_text(
        "2026-12-01T14:30:00+00:00 ERROR api DB timeout after 5000ms on orders.insert\n"
        "2026-12-01T14:30:01+00:00 ERROR api DB timeout after 3000ms on orders.insert\n")
    monkeypatch.setenv("LOGSLEUTH_DB", str(tmp_path / "t.duckdb"))
    monkeypatch.setenv("LOGSLEUTH_HMAC_KEY", KEY)
    assert runner.invoke(app, ["ingest", str(tmp_path)]).exit_code == 0

    result = runner.invoke(app, ["issues"])
    assert result.exit_code == 0, result.output
    assert "DB timeout after <*> on orders.insert" in result.output