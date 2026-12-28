import duckdb
import pytest
from typer.testing import CliRunner

from logsleuth import cli, store
from logsleuth.cli import app

LINE = "2026-12-01T14:30:00+00:00 ERROR api {} user=ali@example.com\n"


@pytest.fixture
def ingest(tmp_path, monkeypatch):
    monkeypatch.setenv("LOGSLEUTH_DB", str(tmp_path / "t.duckdb"))
    monkeypatch.setenv("LOGSLEUTH_HMAC_KEY", "test-key-0123456789abcdef")
    return lambda *args: CliRunner().invoke(app, ["ingest", *map(str, args)])


def write(path, *messages):
    path.parent.mkdir(exist_ok=True)
    path.write_text("".join(LINE.format(m) for m in messages))
    return path


def query(sql):
    con = store.connect()
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def messages():
    return sorted(m.split(" user=")[0] for (m,) in query("SELECT message FROM logs"))


def test_the_same_content_is_skipped_even_under_another_name(tmp_path, ingest):
    a = write(tmp_path / "a.log", "one", "two")
    copy = write(tmp_path / "copy.log", "one", "two")
    assert ingest(a, copy, a).exit_code == 0  # also within one command
    result = ingest(a)
    assert result.exit_code == 0 and "skipped" in result.output
    assert "Nothing new to ingest" in result.output
    assert messages() == ["one", "two"]
    assert query("SELECT count(*) FROM runs") == [(1,)]


def test_replace_swaps_only_that_files_lines(tmp_path, ingest):
    a, b = write(tmp_path / "a.log", "one"), write(tmp_path / "b.log", "two")
    ingest(a, b)
    renamed = a.rename(tmp_path / "renamed.log")
    result = ingest(renamed, renamed, "--replace")
    assert result.exit_code == 0 and "(replaced)" in result.output
    assert messages() == ["one", "two"]
    assert query("SELECT source FROM logs ORDER BY source") == [("b.log",), ("renamed.log",)]
    assert "skipped" in ingest(renamed).output  # still recognized afterwards


def test_replace_never_deletes_another_file_with_the_same_name(tmp_path, ingest):
    a = write(tmp_path / "a" / "app.log", "one")
    b = write(tmp_path / "b" / "app.log", "two")
    ingest(a, b)
    assert "not replaced" in ingest(a, "--replace").output
    assert messages() == ["one", "two"]


def test_a_log_that_grew_gets_a_note(tmp_path, ingest):
    ingest(write(tmp_path / "a.log", "one"))
    assert "stored twice" in ingest(write(tmp_path / "a.log", "one", "two")).output
    assert messages() == ["one", "one", "two"]


@pytest.mark.parametrize("args", [[], ["--replace"]])
def test_a_failed_file_stores_nothing_and_can_be_tried_again(tmp_path, ingest, monkeypatch, args):
    good, bad = write(tmp_path / "a.log", "one"), write(tmp_path / "b.log", *["two"] * 1500)
    if args:
        ingest(good, bad)
    before = messages()

    def read_then_fail(path):
        for i, line in enumerate(real(path)):
            if path == bad and i == 1200:  # after one full batch was inserted
                raise OSError("disk problem")
            yield line
    real = cli.read_lines
    monkeypatch.setattr(cli, "read_lines", read_then_fail)
    assert ingest(good, bad, *args).exit_code != 0
    assert messages() == (before or ["one"])  # b.log is all there or not at all
    # The file that was stored has its run, so the Privacy Report knows about it.
    assert query("SELECT files, lines, pii_counts FROM runs ORDER BY started_at DESC LIMIT 1") == [
        ('["a.log"]', 1, '{"email": 1}')]
    monkeypatch.setattr(cli, "read_lines", real)
    ingest(bad)
    assert messages() == ["one", *["two"] * 1500]


def test_empty_files_are_not_duplicates_of_each_other(tmp_path, ingest):
    assert "skipped" not in ingest(write(tmp_path / "a.log"), write(tmp_path / "b.log")).output


def test_a_database_from_before_this_table_keeps_its_logs(tmp_path, ingest):
    a = write(tmp_path / "a.log", "one")
    ingest(a)
    con = duckdb.connect(str(tmp_path / "t.duckdb"))
    con.execute("DROP TABLE files")
    con.close()
    assert store.search(store.connect(read_only=True))  # reading works without the table
    ingest(write(tmp_path / "b.log", "two"))
    assert messages() == ["one", "two"]
