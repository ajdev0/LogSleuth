"""Find sensitive values and replace them with keyed pseudonymous tokens.

Tokens are HMAC-SHA256 based: irreversible, but the same value always maps
to the same token, so logs stay traceable without exposing personal data.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace

from logsleuth.parser import LogRecord


def luhn_ok(digits: str) -> bool:
    """Luhn checksum, used by card numbers and Saudi national IDs."""
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


@dataclass(frozen=True)
class Detector:
    """A regex for one kind of sensitive value, plus an optional check."""
    kind: str
    pattern: re.Pattern
    priority: int  # wins over lower-priority detectors when matches overlap
    validate: Callable[[str], bool] | None = None
    # Every match contains one of these (lowercase). If none is in the line, the regex
    # can't match, so it's skipped: a substring check is far cheaper than a regex.
    needs: tuple[str, ...] = ()


# Speed: these run on every line. Python's regex engine is slow when a pattern starts
# with a "not after" check, because it tries that at every character. So the number
# patterns first test for the character a match must start with. Matches are the same;
# test_redactor.py compares them with the plain versions on random text.
DETECTORS = [
    Detector("jwt", re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]+"), 100,
             needs=("eyj",)),
    Detector("api_key", re.compile(
        r"\b(?:AKIA[0-9A-Z]{16}|(?:sk|pk|api|key)[_-][A-Za-z0-9_-]{16,})\b"), 90,
             needs=("akia", "sk_", "sk-", "pk_", "pk-", "api_", "api-", "key_", "key-")),
    Detector("email", re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b"), 80, needs=("@",)),
    # Precise location is personal data (it can reveal home or work). Matches a
    # decimal after location keys, in query strings (lat=24.7) and JSON ("lat":24.7).
    # Key and value may be quoted ("lat":"24.7"), also with escaped quotes, as in JSON
    # stored inside a string.
    # Priority above cards and phones, which long coordinates were mistaken for.
    Detector("geo", re.compile(
        r'(?i)\b(?:lat|latitude|lng|lon|long|longitude)\\*["\']?\s*[=:]\s*\\*["\']?'
        r'(?P<v>[+-]?\d{1,3}\.\d+)'), 75,
             needs=("lat", "lng", "lon")),
    # Real cards start with 2-6 (issuer prefix) and are never preceded by "+";
    # this stops phone numbers like 001-564-217-0805 being labeled as cards.
    Detector("credit_card", re.compile(r"[2-6](?<![\d+][2-6])(?:[ -]?\d){12,18}(?!\d)"), 70,
             lambda s: luhn_ok(re.sub(r"\D", "", s))),
    Detector("national_id", re.compile(r"[12](?<!\d[12])\d{9}(?!\d)"), 65, luhn_ok),
    Detector("ip", re.compile(
        r"(?=\d{1,3}\.\d)(?<![\d.])(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}"
        r"(?:25[0-5]|2[0-4]\d|1?\d?\d)(?![\d.])"), 60),
    # Not after "-" and at least 9 digits: keeps request IDs like r-47378190
    # intact, otherwise request tracing across services would break.
    Detector("phone", re.compile(
        r"(?=[+(\d])(?<![\w.-])(?:\+?\d{1,3}[ .-]?)?(?:\(\d{2,4}\)|\d{2,4})[ .-]?"
        r"\d{3,4}[ .-]?\d{3,4}(?:\s?x\d{1,5})?(?![\w.])"), 50,
        lambda s: len(re.sub(r"\D", "", s.split("x")[0])) >= 9),
]


def _may_match(det: Detector, lowered: str) -> bool:
    # A plain loop: any() with a generator costs more than the checks themselves.
    for part in det.needs:
        if part in lowered:
            return True
    return not det.needs


# Pino writes the time as a bare number ("time": 1796135400123), which looks like a phone
# number or a national ID. Only this exact shape is let through: a 10-digit (seconds) or
# 13-digit (milliseconds) number starting with 1, right after one of the time keys that
# parser.py reads. Any other number under these keys is still masked.
EPOCH = re.compile(r"1\d{9}(?:\d{3})?")
TIME_KEYS = tuple(f'"{key}":{space}' for key in ("time", "ts", "timestamp") for space in ("", " "))


def _is_log_time(text: str, start: int, end: int) -> bool:
    return text.endswith(TIME_KEYS, 0, start) and bool(EPOCH.fullmatch(text, start, end))


def find_spans(text: str) -> list[tuple[int, int, str]]:
    """Return (start, end, kind) for every sensitive value in text.

    When two matches overlap (an IP can look like a phone), the
    higher-priority detector wins, so each value gets the right label.
    """
    found = []
    lowered = text.lower()
    for det in DETECTORS:
        if not _may_match(det, lowered):
            continue
        for m in det.pattern.finditer(text):
            # A pattern with a named group "v" masks only that part (the value),
            # keeping context like "latitude=" readable.
            start, end = m.span("v") if "v" in det.pattern.groupindex else m.span()
            value = text[start:end]
            if det.validate and not det.validate(value):
                continue
            if _is_log_time(text, start, end):
                continue
            found.append((start, end, det.priority, det.kind))
    found.sort(key=lambda s: (-s[2], s[0]))
    chosen: list[tuple[int, int, int, str]] = []
    for s in found:
        if all(s[1] <= c[0] or s[0] >= c[1] for c in chosen):
            chosen.append(s)
    return [(s, e, k) for s, e, _, k in sorted(chosen)]


class Redactor:
    """Replaces sensitive values with tokens and counts what it replaced."""

    def __init__(self, key: bytes):
        if len(key) < 16:
            raise ValueError("HMAC key must be at least 16 bytes")
        self._key = key
        self.counts: Counter[str] = Counter()  # feeds the Privacy Report

    @classmethod
    def from_env(cls) -> Redactor:
        """Load the key from LOGSLEUTH_HMAC_KEY.

        Fails closed: no key means no ingest, never a weak default key.
        """
        key = os.environ.get("LOGSLEUTH_HMAC_KEY")
        if not key:
            raise RuntimeError(
                "LOGSLEUTH_HMAC_KEY is not set. Generate one with: openssl rand -hex 32")
        return cls(key.encode())

    def token(self, kind: str, value: str) -> str:
        """Same value + same key -> same token. Without the key, guesses can't be checked."""
        if kind == "email":
            value = value.lower()  # Ali@Example.com and ali@example.com are one person
        digest = hmac.new(self._key, f"{kind}:{value}".encode(), hashlib.sha256)
        return f"<{kind}:{digest.hexdigest()[:10]}>"

    def _mask(self, text: str) -> tuple[str, Counter[str]]:
        """Return text with every sensitive value swapped for its token, and what was swapped."""
        out, last, counts = [], 0, Counter()
        for start, end, kind in find_spans(text):
            out.append(text[last:start])
            out.append(self.token(kind, text[start:end]))
            counts[kind] += 1
            last = end
        out.append(text[last:])
        return "".join(out), counts

    def redact(self, text: str) -> str:
        """Return text with every sensitive value swapped for its token."""
        masked, counts = self._mask(text)
        self.counts.update(counts)
        return masked

    def redact_record(self, rec: LogRecord) -> LogRecord:
        """Return a redacted copy; the original record is never modified."""
        message, in_message = self._mask(rec.message)
        raw, in_raw = self._mask(rec.raw)
        # The message is built from the raw line, so most values are in both. For each kind,
        # take the larger count (what | does): each value counts once, wherever it was found.
        self.counts.update(in_message | in_raw)
        return replace(rec, message=message, raw=raw)
