from logsleuth.redactor import Redactor

KEY = b"test-key-0123456789abcdef"


def test_email_is_replaced_consistently():
    r = Redactor(KEY)
    a = r.redact("user=Ali@Example.com")
    b = r.redact("contact ali@example.com")
    assert "example.com" not in a
    assert a.split("=")[1] == b.split(" ")[1]  # same person -> same token


def test_different_key_gives_different_token():
    assert Redactor(KEY).redact("a@b.com") != Redactor(b"another-key-987654321").redact("a@b.com")


def test_valid_card_redacted_invalid_left():
    r = Redactor(KEY)
    assert "<credit_card:" in r.redact("card=4111111111111111")
    assert "4111111111111112" in r.redact("order=4111111111111112")  # fails Luhn


def test_saudi_national_id():
    r = Redactor(KEY)
    assert "<national_id:" in r.redact("id=1000000008")
    assert "1000000007" not in r.redact("id=1000000007")  # fails checksum


def test_ip_jwt_phone():
    out = Redactor(KEY).redact(
        "ip=37.144.103.224 auth=eyJhbGciOi.eyJzdWIiOi.abc123 phone=+1-202-555-0143")
    assert "<ip:" in out and "<jwt:" in out and "<phone:" in out
    assert "37.144" not in out and "202-555" not in out


def test_timestamps_are_not_redacted():
    out = Redactor(KEY).redact("2026-12-01T14:30:00.854+00:00 INFO ok")
    assert out.startswith("2026-12-01T14:30:00.854+00:00")

def test_request_ids_are_not_redacted():
    out = Redactor(KEY).redact("POST /api/checkout 200 req=r-47378190")
    assert out.endswith("req=r-47378190")

def test_gps_coordinates_in_query_strings():
    out = Redactor(KEY).redact("GET /search?latitude=24.7136123&longitude=46.6753456 200")
    assert out.count("<geo:") == 2
    assert "latitude=" in out and out.endswith(" 200")  # key and status code stay readable
    assert "<phone:" not in out and "<credit_card:" not in out


def test_gps_coordinates_in_json():
    out = Redactor(KEY).redact('{"lat": 24.713612345678901, "lng":46.67534}')
    assert out.count("<geo:") == 2
    assert "<credit_card:" not in out
