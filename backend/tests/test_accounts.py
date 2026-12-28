import sqlite3
import stat
from concurrent.futures import ThreadPoolExecutor

import duckdb
import pytest
from typer.testing import CliRunner

from logsleuth import accounts
from logsleuth.accounts import AccountError
from logsleuth.cli import app

GOOD = "made up words for tests"


@pytest.fixture
def con(tmp_path):
    con = accounts.connect(tmp_path / "accounts.db")
    yield con
    con.close()


def test_password_is_stored_only_as_an_argon2id_hash(con, tmp_path):
    accounts.create_owner(con, "Owner@Example.com ", GOOD)
    email, stored, owner = con.execute(
        "SELECT email, password_hash, is_owner FROM users").fetchone()
    assert (email, owner) == ("owner@example.com", 1)
    assert stored.startswith("$argon2id$")
    assert GOOD.encode() not in (tmp_path / "accounts.db").read_bytes()
    assert accounts.verify_password(stored, GOOD)
    assert not accounts.verify_password(stored, GOOD + "x")


def test_hash_meets_the_owasp_minimum_and_has_its_own_salt():
    a, b = accounts.hash_password(GOOD), accounts.hash_password(GOOD)
    assert a != b
    settings = dict(x.split("=") for x in a.split("$")[3].split(","))
    assert int(settings["m"]) >= 19 * 1024 and int(settings["t"]) >= 2


@pytest.mark.parametrize("password", ["", "x" * 14, "x" * 129])
def test_passwords_of_the_wrong_length_are_refused(password):
    with pytest.raises(AccountError):
        accounts.hash_password(password)


def test_limits_themselves_and_any_characters_are_allowed():
    for password in ("x" * 15, "x" * 128, "كلمة مرور طويلة جدا 🔑"):
        assert accounts.verify_password(accounts.hash_password(password), password)


def test_same_letters_typed_differently_match():
    composed, separate = "caf\u00e9 caf\u00e9 caf\u00e9 caf\u00e9", "cafe\u0301 " * 3 + "cafe\u0301"
    assert accounts.verify_password(accounts.hash_password(composed), separate)


def test_wrong_input_never_verifies():
    assert not accounts.verify_password("not a hash", GOOD)
    assert not accounts.verify_password(accounts.hash_password(GOOD), "x" * 1_000_000)


@pytest.mark.parametrize("email", ["", "ali", "ali@", "a b@example.com", "a@b@example.com",
                                   "x" * 250 + "@example.com"])
def test_bad_emails_are_refused(email):
    with pytest.raises(AccountError):
        accounts.normalize_email(email)


def test_only_one_owner_even_when_created_at_the_same_time(tmp_path):
    path = tmp_path / "accounts.db"

    def create(i):
        con = accounts.connect(path)
        try:
            accounts.create_owner(con, f"owner{i}@example.com", GOOD)
            return True
        except AccountError:
            return False
        finally:
            con.close()

    with ThreadPoolExecutor(4) as pool:
        assert sum(pool.map(create, range(4))) == 1


def test_file_is_private_and_a_newer_one_is_refused(con, tmp_path):
    path = tmp_path / "accounts.db"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    con.execute(f"PRAGMA user_version = {accounts.VERSION + 1}")
    with pytest.raises(AccountError, match="newer version"):
        accounts.connect(path)


def test_accounts_file_sits_next_to_the_log_database(monkeypatch):
    monkeypatch.delenv("LOGSLEUTH_ACCOUNTS_DB", raising=False)
    monkeypatch.setenv("LOGSLEUTH_DB", "/data/logsleuth.duckdb")
    assert str(accounts.default_path()) == "/data/accounts.db"
    monkeypatch.setenv("LOGSLEUTH_ACCOUNTS_DB", "/safe/a.db")
    assert str(accounts.default_path()) == "/safe/a.db"


def run(tmp_path, monkeypatch, typed):
    monkeypatch.delenv("LOGSLEUTH_ACCOUNTS_DB", raising=False)
    monkeypatch.setenv("LOGSLEUTH_DB", str(tmp_path / "logs.duckdb"))
    return CliRunner().invoke(app, ["create-owner"], input=typed)


def test_create_owner_command_works_once_even_during_an_ingest(tmp_path, monkeypatch):
    busy = duckdb.connect(str(tmp_path / "logs.duckdb"))  # what a running ingest holds
    first = run(tmp_path, monkeypatch, f"me@example.com\n{GOOD}\n{GOOD}\n")
    busy.close()
    assert first.exit_code == 0, first.output
    assert GOOD not in first.output
    again = run(tmp_path, monkeypatch, "")
    assert again.exit_code == 1 and "already an owner" in again.output


def test_create_owner_command_refuses_a_short_password(tmp_path, monkeypatch):
    result = run(tmp_path, monkeypatch, "me@example.com\nshort\nshort\n")
    assert result.exit_code == 1 and "15 to 128" in result.output
    con = sqlite3.connect(tmp_path / "accounts.db")
    assert con.execute("SELECT count(*) FROM users").fetchone()[0] == 0
    con.close()
