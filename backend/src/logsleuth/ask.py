"""Answer a question about the logs: gather evidence, check it, ask the model."""
from dataclasses import dataclass
from datetime import UTC, datetime

from logsleuth import llm, store
from logsleuth.guard import check_prompt
from logsleuth.issues import build_issues
from logsleuth.prompt import build_messages

OLDEST = datetime.min.replace(tzinfo=UTC)


@dataclass
class Answer:
    text: str
    lines: list[tuple]  # the numbered evidence lines, so citations like [3] can be shown


def gather_context(con, max_issues: int = 8):
    """Top issues plus a few example lines each, in time order.

    Sending every line would overflow a small model; examples per issue keep
    the evidence compact while still showing what happened first.
    """
    issues = build_issues(store.rows_for_issues(con))[:max_issues]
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
