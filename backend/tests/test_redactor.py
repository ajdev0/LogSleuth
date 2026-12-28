import random
import re
from collections import Counter

import pytest

from logsleuth.parser import parse_line
from logsleuth.redactor import DETECTORS, Redactor, _may_match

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


# The same detectors written plainly, without the speed tricks in redactor.py.
PLAIN = {
    "credit_card": r"(?<![\d+])[2-6](?:[ -]?\d){12,18}(?!\d)",
    "national_id": r"(?<!\d)[12]\d{9}(?!\d)",
    "ip": r"(?<![\d.])(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}"
          r"(?:25[0-5]|2[0-4]\d|1?\d?\d)(?![\d.])",
    "phone": r"(?<![\w.-])(?:\+?\d{1,3}[ .-]?)?(?:\(\d{2,4}\)|\d{2,4})[ .-]?"
             r"\d{3,4}[ .-]?\d{3,4}(?:\s?x\d{1,5})?(?![\w.])",
}
# Pieces that build values, near-misses and awkward neighbors when joined at random.
PIECES = [*"0123456789" * 2, *" .-+()x_:=\"@\n", "a", "٣", "é", "K", "İ", "192.168.1.20", "255.255.",
          "4111 1111 1111 1111", "4111111111111111", "1000000008", "+966512345678", "(011) 456",
          "eyJ", "eyJhbGciOi.eyJzdWIi.sig-1", "AKIA", "AKIAABCDEFGHIJKLMNOP", "SK-", "sk-", "key_",
          "abcdefghijklmnop1234", "ali@example.com", "LAT=", "lng\":", "Longitude: ", "24.7136"]


def test_fast_detectors_match_exactly_what_the_plain_ones_do():
    rng = random.Random(1)
    matched = Counter()
    for _ in range(20_000):
        text = "".join(rng.choices(PIECES, k=rng.randint(1, 14)))
        for det in DETECTORS:
            spans = [m.span() for m in det.pattern.finditer(text)]
            matched[det.kind] += bool(spans)
            if det.kind in PLAIN:
                assert spans == [m.span() for m in re.finditer(PLAIN[det.kind], text)], text
            if spans:  # skipping this detector here would leak the value
                assert _may_match(det, text.lower()), (det.kind, text)
    # The random text must really exercise every detector, or the test proves nothing.
    assert all(matched[det.kind] > 50 for det in DETECTORS), matched


@pytest.mark.parametrize("text", [
    '{"level": 30, "time": 1796135400123, "pid": 1}',
    '{"level":30,"time":1796135400123,"pid":1}',
    '{"ts": 1796135400}',
    '{"timestamp": 1000000008}',  # also passes the national ID checksum
])
def test_log_times_are_not_masked(text):
    assert Redactor(KEY).redact(text) == text


@pytest.mark.parametrize("text", [
    '{"time": "+966512345678"}',
    '{"time": 966512345678}',        # a phone number, not a time
    '{"ts": 4111111111111111}',      # a card number
    '{"phone": 1796135400123}',      # the same digits under another key
    '{"uptime": 1796135400123}',
    'time=1796135400123',
    '{"time": 1796135400123, "phone": 1796135400123}',
])
def test_other_numbers_near_time_keys_are_still_masked(text):
    assert "<" in Redactor(KEY).redact(text)


def test_report_counts_values_found_only_in_the_raw_line():
    r = Redactor(KEY)
    r.redact_record(parse_line(
        '{"msg":"login ali@example.com","req":{"headers":{"x-forwarded-for":"37.144.103.224"}}}',
        "app.log"))
    assert r.counts == {"email": 1, "ip": 1}  # the email is in message and raw, but is one value


def test_report_counts_plain_lines_once_and_repeated_values_each_time():
    r = Redactor(KEY)
    r.redact_record(parse_line(
        "2026-12-01T14:30:00+00:00 INFO mail from=a@example.com to=b@example.com", "app.log"))
    assert r.counts == {"email": 2}


@pytest.mark.parametrize("text", [
    '{"lat": "24.713612", "lng":"46.675345"}',
    '{"latitude": "24.7136123", "longitude": "46.675345678901234"}',  # looked like phone and card
    r'{"body": "{\"lat\":\"24.713612\",\"lng\": 46.675345}"}',         # JSON inside a string
    "{'lat': '24.713612', 'lon': 46.675345}",
    'lat="24.713612" lng=\'-46.675345\'',
    "lat=+24.713612&lng=46.675345",
])
def test_quoted_coordinates_are_masked_whole(text):
    r = Redactor(KEY)
    out = r.redact(text)
    assert r.counts == {"geo": 2}
    assert not re.search(r"\d\.|24|46", re.sub(r"<geo:\w+>", "", out)), out


def test_a_coordinate_gets_the_same_token_with_and_without_quotes():
    r = Redactor(KEY)
    assert r.redact('"lat": "24.713612"').replace('"<', "<").replace('>"', ">") == \
        r.redact('"lat": 24.713612')


@pytest.mark.parametrize("text", ['{"flat": "24.7136"}', '{"latency": "24.7136"}', '{"lat": "north"}'])
def test_similar_fields_are_not_coordinates(text):
    assert Redactor(KEY).redact(text) == text
