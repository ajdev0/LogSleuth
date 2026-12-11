"""Turn raw log lines (JSON or plain text) into one standard LogRecord.

Every later stage (redaction, storage, search, clustering, AI) works with
LogRecord only, so format differences are handled once, here.
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


@dataclass
class LogRecord:
    """One log line in a standard shape. Fields are None when unknown."""
    ts: datetime | None
    service: str | None
    level: str | None
    request_id: str | None
    message: str
    raw: str      # the original line; contains PII until redacted
    source: str   # file name the line came from


# "<ISO timestamp> <LEVEL> <service> <message>", the common plain-text layout.
PLAIN = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2}T\S+)\s+(?P<level>[A-Za-z]+)\s+"
    r"(?P<service>[\w.-]+)\s+(?P<msg>.*)$"
)
REQ_ID = re.compile(r"\b(?:req|request_id)=(?P<rid>[\w-]+)")

# Apps spell levels differently; normalize so filters work across services.
LEVEL_ALIASES = {"WARNING": "WARN", "ERR": "ERROR", "CRITICAL": "FATAL"}


def _ts(value) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _level(value) -> str | None:
    if not value:
        return None
    v = str(value).upper()
    return LEVEL_ALIASES.get(v, v)


def _rid(text: str) -> str | None:
    m = REQ_ID.search(text)
    return m["rid"] if m else None


def parse_line(line: str, source: str) -> LogRecord:
    """Parse one line. Tries JSON first (cheap and exact), then plain text."""
    line = line.rstrip("\n")

    if line.lstrip().startswith("{"):
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            pass  # looked like JSON but isn't; fall through to plain text
        else:
            msg = str(d.get("msg") or d.get("message") or "")
            return LogRecord(
                ts=_ts(d.get("ts") or d.get("timestamp")),
                service=d.get("service"),
                level=_level(d.get("level")),
                request_id=d.get("request_id") or _rid(msg),
                message=msg, raw=line, source=source,
            )

    m = PLAIN.match(line)
    if m:
        return LogRecord(
            ts=_ts(m["ts"]), service=m["service"], level=_level(m["level"]),
            request_id=_rid(m["msg"]), message=m["msg"], raw=line, source=source,
        )

    # Unknown format: keep the line rather than drop it. An unparseable
    # line might be the one that explains the outage.
    return LogRecord(None, None, None, _rid(line), line, line, source)


def parse_file(path: Path) -> Iterator[LogRecord]:
    """Yield records one at a time, so memory stays flat on huge files."""
    # errors="replace": a broken byte shouldn't crash a 5 GB ingest.
    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.strip():
                yield parse_line(line, path.name)