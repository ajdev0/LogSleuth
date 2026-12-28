"""Turn raw log lines into one standard LogRecord.

Supported: plain text ("<ISO time> <LEVEL> <service> <message>"), JSON lines,
Pino-style JSON (numeric levels, epoch-millisecond time), and any of these
behind a Docker timestamp prefix ("docker logs --timestamps").

Every later stage works with LogRecord only, so format differences are
handled once, here.
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path


@dataclass
class LogRecord:
    """One log line in a standard shape. Fields are None when unknown."""
    ts: datetime | None
    service: str | None
    level: str | None
    request_id: str | None
    message: str
    raw: str      # the original line (secret fields dropped); contains PII until redacted
    source: str   # file name the line came from


# "<ISO timestamp> <LEVEL> <service> <message>", the common plain-text layout.
PLAIN = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2}T\S+)\s+(?P<level>[A-Za-z]+)\s+"
    r"(?P<service>[\w.-]+)\s+(?P<msg>.*)$"
)
# "docker logs --timestamps" puts an RFC 3339 time (nanoseconds, Z) before each line.
DOCKER_PREFIX = re.compile(r"^(?P<ts>\d{4}-\d{2}-\d{2}T[\d:.]+Z)\s(?P<rest>.*)$")
REQ_ID = re.compile(r"\b(?:req|request_id)=(?P<rid>[\w-]+)")

# Apps spell levels differently; normalize so filters work across services.
LEVEL_ALIASES = {"WARNING": "WARN", "ERR": "ERROR", "CRITICAL": "FATAL"}

# JSON keys whose values are secrets our pattern detectors can't recognize
# (session cookies, bearer tokens, passwords). Matched as substrings, so
# "x-auth-token" is caught too; dropping a harmless field is the safe mistake.
SECRET_KEY_PARTS = ("authorization", "cookie", "password", "passwd", "secret",
                    "token", "api_key", "apikey", "x-api-key")


def _is_secret(key: str) -> bool:
    return any(p in key.lower() for p in SECRET_KEY_PARTS)


def _drop_secrets(value):
    """Replace values under secret-looking keys with "[dropped]", at any depth."""
    if isinstance(value, dict):
        return {k: "[dropped]" if _is_secret(k)
                else _drop_secrets(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_drop_secrets(v) for v in value]
    return value


# Log shippers split long lines, so JSON can arrive in pieces that don't parse.
# A key and its colon; the quotes may be escaped (JSON inside a string).
KEY = re.compile(r'"([^"\\]*)\\*"\s*:\s*')
# How a later piece can start: inside a key or just after it (its value follows)...
KEY_TAIL = re.compile(r'(?:[^"\\]*")?\s*:\s*(?=\S)')
# ...or inside a string value (perhaps right after a backslash), or right before one.
VALUE_TAIL = re.compile(r'\s*\\|(?:[^"\\]|\\.)*"\s*[,}\]]|\s*"(?:[^"\\]|\\.)*"\s*[,}\]]')
# The next field, where it's clear again which key a value belongs to.
NEXT_FIELD = re.compile(r',\s*"[^"\\]*"\s*:')
DECODER = json.JSONDecoder()


def _skip_value(text: str, start: int) -> int:
    """Where the JSON value at start ends. If it can't be read, the rest of the text."""
    try:
        return DECODER.raw_decode(text, start)[1]
    except (ValueError, RecursionError):
        return len(text)


def _drop_secrets_in_text(text: str) -> str:
    """Like _drop_secrets, for text that isn't valid JSON but may contain pieces of it.

    When unsure, it drops: a piece that starts mid-value doesn't say whether that
    value was a secret.
    """
    if '"' not in text:
        return text
    out, pos = [], 0
    if '":' in text or text.rstrip().endswith("}"):
        key_tail = KEY_TAIL.match(text)
        if key_tail or VALUE_TAIL.match(text):
            # The value may contain quotes and commas itself, so don't guess where it
            # ends: drop everything up to the next field.
            if key_tail and text[key_tail.end()] in "{[":
                pos = _skip_value(text, key_tail.end())
            m = NEXT_FIELD.search(text, pos)
            pos = m.start() if m else len(text)
            out.append("[dropped]")
    while m := KEY.search(text, pos):
        out.append(text[pos:m.end()])
        pos = m.end()
        if _is_secret(m[1]):
            pos = _skip_value(text, pos)
            out.append('"[dropped]"')
    return "".join(out) + text[pos:]


def _ts(value) -> datetime | None:
    try:
        if isinstance(value, (int, float)):
            # Epoch time: milliseconds (Pino, JavaScript) if huge, otherwise seconds.
            seconds = value / 1000 if value > 1e11 else value
            return datetime.fromtimestamp(seconds, tz=UTC)
        ts = datetime.fromisoformat(value)  # Python 3.11+ handles "Z" and nanoseconds
        offset = ts.utcoffset()
        # DuckDB can't read offsets with fractions of a second.
        return ts.astimezone(UTC) if offset and offset.microseconds else ts
    except (TypeError, ValueError, OverflowError, OSError):
        return None  # not a time, or one no calendar can hold (NaN, 1e300)


def _level(value) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        # Pino and Bunyan: 10 trace, 20 debug, 30 info, 40 warn, 50 error, 60 fatal.
        for threshold, name in ((60, "FATAL"), (50, "ERROR"), (40, "WARN"),
                                (30, "INFO"), (20, "DEBUG")):
            if value >= threshold:
                return name
        return "TRACE"
    v = str(value).upper()
    return LEVEL_ALIASES.get(v, v)


def _rid(text: str) -> str | None:
    m = REQ_ID.search(text)
    return m["rid"] if m else None


def _parse_json(body: str, source: str) -> LogRecord | None:
    """Parse a JSON log line, or return None if it isn't valid JSON."""
    try:
        d = json.loads(body)
    except json.JSONDecodeError:
        return None
    if not isinstance(d, dict):
        return None
    if "\\ud" in body or "\\uD" in body:
        # Half of a two-part character (a lone surrogate, e.g. from a cut-off emoji)
        # is not valid text and can't be stored: replace it with "?".
        d = json.loads(json.dumps(d, ensure_ascii=False).encode(errors="replace"))
    d = _drop_secrets(d)
    req = d.get("req") if isinstance(d.get("req"), dict) else {}
    res = d.get("res") if isinstance(d.get("res"), dict) else {}
    err = d.get("err") if isinstance(d.get("err"), dict) else {}

    # Build a readable message: the log text plus key request/error details,
    # so similar failures cluster together and the AI can see what happened.
    parts = [str(d.get("msg") or d.get("message") or "")]
    if req.get("method"):
        parts.append(f"{req['method']} {req.get('url', '')}")
    if res.get("statusCode"):
        parts.append(str(res["statusCode"]))
    if err.get("message"):
        parts.append(f"{err.get('type', 'Error')}: {err['message']}")
    message = " ".join(p for p in parts if p)

    return LogRecord(
        ts=_ts(d.get("ts") or d.get("time") or d.get("timestamp")),
        service=d.get("service") or d.get("name") or Path(source).stem,
        level=_level(d.get("level")),
        request_id=d.get("request_id") or req.get("id") or d.get("reqId") or _rid(message),
        message=message,
        raw=json.dumps(d),  # the cleaned JSON, never the original with secrets
        source=source,
    )


# Stored instead of a JSON line that is too big to read. Its secret fields can't be
# found and dropped, so the content itself must not be stored.
UNREADABLE = "[line not stored: its JSON is nested too deeply or has a number that is too long]"


def parse_line(line: str, source: str) -> LogRecord:
    """Parse one line. Strips a Docker prefix, then tries JSON, then plain text."""
    line = line.rstrip("\n")
    outer_ts, body = None, line
    m = DOCKER_PREFIX.match(line)
    if m:
        outer_ts, body = _ts(m["ts"]), m["rest"]

    if body.lstrip().startswith("{"):
        try:
            rec = _parse_json(body, source)
        except (RecursionError, ValueError):
            return LogRecord(outer_ts, Path(source).stem, None, None,
                             UNREADABLE, UNREADABLE, source)
        if rec:
            rec.ts = rec.ts or outer_ts
            return rec

    # Not JSON, or only a piece of it: secret fields must go here too.
    prefix = line[:len(line) - len(body)]
    body = _drop_secrets_in_text(body)
    line = prefix + body

    m = PLAIN.match(body)
    if m:
        return LogRecord(
            ts=_ts(m["ts"]), service=m["service"], level=_level(m["level"]),
            request_id=_rid(m["msg"]), message=m["msg"], raw=line, source=source,
        )

    # Unknown format: keep the line rather than drop it. An unparseable
    # line might be the one that explains the outage.
    service = Path(source).stem if outer_ts else None
    return LogRecord(outer_ts, service, None, _rid(body), body, line, source)


def read_lines(path: Path) -> Iterator[str]:
    """Yield non-empty lines one at a time, so memory stays flat on huge files."""
    # errors="replace": a broken byte shouldn't crash a 5 GB ingest.
    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.strip():
                yield line


def parse_file(path: Path) -> Iterator[LogRecord]:
    """Yield records one at a time."""
    for line in read_lines(path):
        yield parse_line(line, path.name)
