from logsleuth.parser import parse_line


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
