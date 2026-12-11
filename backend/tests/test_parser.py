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