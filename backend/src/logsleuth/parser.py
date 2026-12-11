"""Turn raw log lines (JSON or plain text) into one standard record."""
from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


@dataclass
class LogRecord:
    ts: datetime | None
    service: str | None
    level: str | None
    request_id: str | None
    message: str
    raw: str
    source: str


PLAIN = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2}T\S+)\s+(?P<level>[A-Za-z]+)\s+"
    r"(?P<service>[\w.-]+)\s+(?P<msg>.*)$"
)
REQ_ID = re.compile(r"\b(?:req|request_id)=(?P<rid>[\w-]+)")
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
    line = line.rstrip("\n")

    if line.lstrip().startswith("{"):
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            pass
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

    # Unknown format: keep the line rather than drop it
    return LogRecord(None, None, None, _rid(line), line, line, source)


def parse_file(path: Path) -> Iterator[LogRecord]:
    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.strip():
                yield parse_line(line, path.name)