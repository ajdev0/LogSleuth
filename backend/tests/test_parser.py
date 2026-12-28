import pytest

from logsleuth import store
from logsleuth.parser import UNREADABLE, parse_line


def test_json_line():
    r = parse_line('{"ts": "2026-12-01T14:30:00.854+00:00", "service": "checkout-api", '
                   '"level": "info", "request_id": "r-1", "msg": "Order created"}', "a.jsonl")
    assert r.service == "checkout-api"
    assert r.level == "INFO"
    assert r.request_id == "r-1"
    assert r.ts is not None


def test_plain_line():
    r = parse_line("2026-12-01T14:30:00.854+00:00 ERROR gateway POST /api/checkout 500 "
                   "req=r-1c80317f user=a@b.com", "gateway.log")
    assert (r.service, r.level, r.request_id) == ("gateway", "ERROR", "r-1c80317f")


def test_level_alias():
    r = parse_line("2026-12-01T14:30:00+00:00 warning db slow query", "x.log")
    assert r.level == "WARN"


def test_unknown_format_is_kept():
    r = parse_line("something weird happened req=r-9", "x.log")
    assert r.message == "something weird happened req=r-9"
    assert r.request_id == "r-9"
    assert r.ts is None

PINO = ('2026-12-20T10:15:30.123456789Z {"level":50,"time":1766225730123,"pid":1,'
        '"hostname":"abc123","req":{"id":"req-7","method":"POST","url":"/orders",'
        '"headers":{"cookie":"session=SECRET123","authorization":"Bearer abc"}},'
        '"res":{"statusCode":500},"err":{"type":"TimeoutError","message":"DB timeout"},'
        '"msg":"request errored"}')


def test_docker_prefixed_pino_line():
    r = parse_line(PINO, "laloop-backend-1.log")
    assert r.level == "ERROR"            # numeric 50 -> ERROR
    assert r.request_id == "req-7"       # from req.id
    assert r.service == "laloop-backend-1"  # falls back to the container/file name
    assert r.ts is not None and r.ts.tzinfo is not None
    assert "POST /orders" in r.message and "500" in r.message
    assert "TimeoutError: DB timeout" in r.message


def test_secret_headers_are_dropped_before_anything_else():
    r = parse_line(PINO, "x.log")
    assert "SECRET123" not in r.raw and "Bearer abc" not in r.raw
    assert "[dropped]" in r.raw


def test_docker_prefixed_plain_text_keeps_time():
    r = parse_line("2026-12-20T10:15:30.000000001Z Server listening on port 3000", "app.log")
    assert r.ts is not None and r.message == "Server listening on port 3000"


GOOD = '{"level":30,"msg":"still here"}'


@pytest.mark.parametrize("line", [
    r'{"msg":"cut off \ud83d"}',
    r'{"service":"\uD800","msg":"x"}',
    r'{"request_id":{"a":"\udfff"},"msg":"x"}',
    '{"time":1e300,"msg":"x"}',
    '{"time":-1e18,"msg":"x"}',
    '{"time":NaN,"msg":"x"}',
    '{"time":Infinity,"msg":"x"}',
    '{"time":99999999999999999999,"msg":"x"}',
    "2026-12-01T00:00:00+01:02:03.5 INFO api x",
    '{"id":' + "9" * 5000 + "}",
    '{"a":' * 100_000 + "1" + "}" * 100_000,
    '{"a":' + "[" * 100_000 + "]" * 100_000 + "}",
], ids=lambda line: line[:24])
def test_one_bad_line_does_not_stop_the_ingest(line):
    con = store.connect(":memory:")
    records = [parse_line(text, "app.log") for text in (GOOD, line, GOOD)]
    assert store.insert_records(con, "default", records, "run1") == 3


def test_broken_character_is_replaced_and_real_emoji_kept():
    r = parse_line(r'{"msg":"cut \ud83d and whole \ud83d\ude00"}', "app.log")
    assert r.message == "cut ? and whole \N{GRINNING FACE}"


@pytest.mark.parametrize("filler", ["9" * 5000, "[" * 100_000 + "]" * 100_000])
def test_unreadable_json_never_stores_its_content(filler):
    r = parse_line('{"password":"hunter2","x":' + filler + "}", "app.log")
    assert r.message == r.raw == UNREADABLE

SPLIT = ('{"level":30,"password":"hunter2-Xk9","req":{"headers":{"cookie":"sid=Zq7w-Lm4","host":"a.b"}},'
         '"x-auth-token" : "tok\\"en-Vb8", "msg":"order created"}')


def test_a_line_split_anywhere_never_stores_a_secret():
    """Both pieces are checked, for every possible cut, with and without a Docker time."""
    secrets = ["hunter2-Xk9", "sid=Zq7w-Lm4", "en-Vb8"]
    chunks = {s[i:i + 3] for s in secrets for i in range(len(s) - 2)}
    for cut in range(1, len(SPLIT)):
        for prefix in ("", "2026-12-20T10:15:30.123456789Z "):
            for piece in (SPLIT[:cut], SPLIT[cut:]):
                r = parse_line(prefix + piece, "app.log")
                leaked = [c for c in chunks if c in r.raw or c in r.message]
                assert not leaked, (cut, r.raw)


@pytest.mark.parametrize("piece", [
    r'", SECRETQ","n":1}',         # cut inside an escaped quote: \\" became "
    r'\\\\"SECRETQ","n":1}',
    ':7:SECRETQ","n":1}',          # looks like ":7" but is the middle of a value
    'ookie":{"a":"SECRETQ","b":"SECRETQ"},"n":1}',
])
def test_piece_starting_mid_value_drops_up_to_the_next_field(piece):
    r = parse_line(piece, "app.log")
    assert "SECRETQ" not in r.raw and r.raw.endswith(',"n":1}')


def test_cut_off_line_keeps_what_is_safe():
    r = parse_line('{"msg":"order created","token":"abc","user":"u-1","cookie":"sid=1', "app.log")
    assert r.message == '{"msg":"order created","token":"[dropped]","user":"u-1","cookie":"[dropped]"'


@pytest.mark.parametrize("line", [
    "Server listening on port 3000",
    'Request failed: {"code":"E1","path":"/a"}',
    'user said "hello", then left',
    '2026-12-01T14:30:00+00:00 WARN gateway Bad user-agent: "curl/8", retrying',
    '{"msg":"cut off here',
])
def test_text_without_secrets_is_unchanged(line):
    assert parse_line(line, "app.log").raw == line


def test_secrets_in_json_inside_plain_text_are_dropped():
    assert "hunter2" not in parse_line('login body={"password":"hunter2"} ok', "app.log").raw
    assert "hunter2" not in parse_line(r'body="{\"password\":\"hunter2\"}"', "app.log").raw
