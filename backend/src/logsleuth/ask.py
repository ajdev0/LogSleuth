"""Answer a question about the logs: gather evidence, check it, ask the model."""
import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from logsleuth import llm, store
from logsleuth.guard import check_prompt
from logsleuth.issues import Issue, build_issues
from logsleuth.prompt import build_messages

OLDEST = datetime.min.replace(tzinfo=UTC)

# An issue that first appears from 2 minutes before to 30 seconds after the
# incident starts is a suspect ("what changed right when it broke?").
ONSET_BEFORE, ONSET_AFTER = timedelta(minutes=2), timedelta(seconds=30)
LEVEL_WEIGHT = {"FATAL": 100, "ERROR": 10, "WARN": 5}
TIMING_BONUS = 50


@dataclass
class Answer:
    text: str
    lines: list[tuple]  # the numbered evidence lines, so citations like [3] can be shown


def incident_onset(issues: list[Issue]) -> datetime | None:
    """Estimate when the incident started: first sighting of the biggest error issue."""
    errors = [i for i in issues if i.level in ("ERROR", "FATAL") and i.first_seen]
    if not errors:
        return None
    return max(errors, key=lambda i: i.count).first_seen


def suspicion(issue: Issue, onset: datetime | None) -> float:
    """How likely an issue is to explain the incident. Higher = more suspicious."""
    score = LEVEL_WEIGHT.get(issue.level, 0)
    if onset and issue.first_seen and onset - ONSET_BEFORE <= issue.first_seen <= onset + ONSET_AFTER:
        score += TIMING_BONUS  # appeared when things broke; background noise was there all along
    # log10: 300 lines beats 3 lines, but only by a little; volume isn't importance.
    return score + math.log10(issue.count + 1)


def rank_issues(issues: list[Issue]) -> list[Issue]:
    """Most suspicious first."""
    onset = incident_onset(issues)
    return sorted(issues, key=lambda i: suspicion(i, onset), reverse=True)


def gather_context(con, max_issues: int = 8):
    """The most suspicious issues plus a few example lines each, in time order.

    Sending every line would overflow a small model, so evidence is selected
    by severity and timing rather than by volume.
    """
    issues = rank_issues(build_issues(store.rows_for_issues(con)))[:max_issues]
    lines: list[tuple] = []
    for issue in issues:
        for row in [*issue.examples, issue.last_example]:
            if row and row not in lines:
                lines.append(row)
    lines.sort(key=lambda r: r[0] or OLDEST)
    return issues, lines


def answer(con, question: str) -> Answer:
    issues, lines = gather_context(con)
    messages = build_messages(question, issues, lines)
    check_prompt("\n".join(m["content"] for m in messages))  # fails closed
    return Answer(text=llm.chat(messages), lines=lines)
