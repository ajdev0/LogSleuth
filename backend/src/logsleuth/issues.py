"""Group similar log lines into issues using the Drain algorithm.

Drain learns templates from messages: "DB timeout after 5000ms on orders.insert"
and "DB timeout after 3000ms on orders.insert" become one issue,
"DB timeout after <*> on orders.insert".
"""
from __future__ import annotations

import re
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime

from drain3 import TemplateMiner
from drain3.template_miner_config import TemplateMinerConfig

from logsleuth import store
from logsleuth.guard import check_scope

# Our redaction tokens differ per person (<email:2568b9573c>), which would
# split one problem into thousands of "issues". Collapse them to their type.
TOKEN = re.compile(r"<([a-z_]+):[0-9a-f]+>")
REQ_ID = re.compile(r"\br-[0-9a-f]{8}\b")
# A measured value and the word before it: "took 52s", "dropped to 63%".
MEASURE = re.compile(r"\b(\w{1,40})[ =:]{1,3}(\d{1,9}(?:\.\d{1,3})?)(ms|s|%)(?![\w%])")
MAX_MEASURES = 10  # per issue, so odd messages can't fill the memory


def normalize(message: str) -> str:
    """Remove per-request detail so identical problems look identical."""
    return REQ_ID.sub("<req>", TOKEN.sub(r"<\1>", message))


@dataclass
class Issue:
    """One distinct problem, with how often and where it happened."""
    template: str
    level: str
    count: int = 0
    services: set[str] = field(default_factory=set)
    first_seen: datetime | None = None
    last_seen: datetime | None = None
    sample: str = ""  # one real (redacted) line, to show users an example
    # First two and last occurrence: compact evidence for the AI to reason about.
    examples: list[tuple] = field(default_factory=list)
    last_example: tuple | None = None
    projects: set[str | None] = field(default_factory=set)  # where the counted lines came from
    request_ids: set[str] = field(default_factory=set)  # only when rows carry them
    # Smaller issues logged for the same requests, e.g. the gateway's 503 for a failed SMS.
    also_seen_in: list[Issue] = field(default_factory=list)
    # Incident questions: "background", "started with the incident" or
    # "started after the incident began". Set by code from the estimated onset.
    phase: str = ""
    # (word before, unit) -> [lines with it, lowest, highest], over every line, not the examples.
    measures: dict[tuple[str, str], list] = field(default_factory=dict)

    def add_measures(self, message: str) -> None:
        found = {(word, unit): (float(number), f"{number}{unit}")
                 for word, number, unit in MEASURE.findall(message)}
        for key, value in found.items():
            if key in self.measures:
                m = self.measures[key]
                m[0], m[1], m[2] = m[0] + 1, min(m[1], value), max(m[2], value)
            elif len(self.measures) < MAX_MEASURES:
                self.measures[key] = [1, value, value]

    @property
    def ranges(self) -> list[str]:
        """Values that vary, such as "took 40s-90s". Only those present in every line."""
        return list(self._varying().values())

    def _varying(self) -> dict[tuple[str, str], str]:
        return {(word, unit): f"{word} {low[1]}-{high[1]}"
                for (word, unit), (n, low, high) in self.measures.items()
                if n == self.count and low[0] != high[0]}

    def with_ranges(self, message: str) -> str:
        """The message with each varying value replaced by its range over all lines."""
        varying = self._varying()
        return MEASURE.sub(lambda m: varying.get((m[1], m[3]), m[0]), message)


def build_issues(rows: Iterable[tuple]) -> list[Issue]:
    """Cluster (ts, service, level, message[, request_id]) rows. Biggest issues first."""
    # Passing a config explicitly stops Drain3 looking for a drain3.ini file.
    miner = TemplateMiner(config=TemplateMinerConfig())
    issues: dict[tuple[int, str], Issue] = {}

    for row in rows:
        ts, service, level, message, *rest = row
        project = getattr(row, "project", None)
        row = store.Line.of((ts, service, level, message, project))  # the four display fields
        cluster_id = miner.add_log_message(normalize(message))["cluster_id"]
        # Same template at different levels (WARN vs ERROR) = separate issues.
        issue = issues.setdefault((cluster_id, level),
                                  Issue(template="", level=level, sample=message))
        issue.count += 1
        issue.projects.add(project)
        issue.add_measures(message)
        if service:
            issue.services.add(service)
        if ts:
            issue.first_seen = min(issue.first_seen or ts, ts)
            issue.last_seen = max(issue.last_seen or ts, ts)
        if rest and rest[0]:
            issue.request_ids.add(rest[0])
        if len(issue.examples) < 2:
            issue.examples.append(row)
        issue.last_example = row

    # Templates can keep generalizing while lines are added, so read them at the end.
    for (cluster_id, _), issue in issues.items():
        issue.template = miner.drain.id_to_cluster[cluster_id].get_template()

    return sorted(issues.values(), key=lambda i: i.count, reverse=True)


_lock = threading.Lock()  # the API answers requests in several threads
# (database, project) -> (data version, issues). Never shared between projects.
_remembered: dict[tuple[str, str], tuple[tuple, list[Issue]]] = {}
MAX_REMEMBERED = 20  # projects, so memory stays bounded


def current_issues(con, project: str) -> list[Issue]:
    """All issues in one project, grouped once and reused until the logs change."""
    with _lock:  # two requests at once: the second waits instead of grouping again
        # Read before the rows: if logs arrive in between, the next call groups again.
        version = store.data_version(con, project)
        key = (version[0], project) if version else None
        if key and key in _remembered and _remembered[key][0] == version:
            issues = _remembered[key][1]
        else:
            issues = build_issues(store.rows_for_issues(con, project, request_ids=True))
            check_scope(project, issues=issues)  # before anything is shown or remembered
            if key:
                _remembered.pop(key, None)  # so the newest is always last
                _remembered[key] = (version, issues)
                if len(_remembered) > MAX_REMEMBERED:
                    del _remembered[next(iter(_remembered))]
    # Copies: callers set phase and also_seen_in, which must not reach the next question.
    return [replace(i, also_seen_in=[]) for i in issues]


def _placeholders(issue: Issue) -> int:
    return issue.template.count("<")


def merge_shared_requests(issues: list[Issue], min_share: float = 0.5) -> list[Issue]:
    """Fold issues that are the same failing requests into the issue that leads.

    If most of an issue's request IDs also appear in a bigger issue, it is shown
    under that issue ("also seen in"), not as a problem of its own. On a tie in
    size, the more descriptive message leads: "SMS gateway returned 503" over
    "POST /api/auth/verify 503 req=<req> user=<email>".
    """
    order = sorted(issues, key=lambda i: (-i.count, _placeholders(i)))
    kept: list[Issue] = []
    for issue in order:
        ids = issue.request_ids
        parent = next((k for k in kept
                       if ids and len(ids & k.request_ids) > min_share * len(ids)), None)
        if parent:
            parent.also_seen_in.append(issue)
        else:
            kept.append(issue)
    return kept
