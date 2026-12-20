"""Answer a question about the logs: gather evidence, check it, ask the model.

Evidence is hybrid retrieval:
  incident suspects  ranked by severity and timing (what broke, and when)
  related issues     ranked by similarity in meaning to the question (RAG)
"""
import math
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx

from logsleuth import embed, llm, store
from logsleuth.guard import (
    check_answer,
    check_prompt,
    looks_like_injection,
    unsafe_partial,
)
from logsleuth.issues import Issue, build_issues
from logsleuth.prompt import build_messages

OLDEST = datetime.min.replace(tzinfo=UTC)

# An issue that first appears from 2 minutes before to 30 seconds after the
# incident starts is a suspect ("what changed right when it broke?").
ONSET_BEFORE, ONSET_AFTER = timedelta(minutes=2), timedelta(seconds=30)
LEVEL_WEIGHT = {"FATAL": 100, "ERROR": 10, "WARN": 5}
TIMING_BONUS = 50
SUSPECTS, RELATED = 5, 3  # evidence budget: small models can only read so much


@dataclass
class Answer:
    text: str
    lines: list[tuple]  # the numbered evidence lines, so citations like [3] can be shown
    warnings: list[str] = field(default_factory=list)  # what the output guard changed

    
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


def similarities(question: str, issues: list[Issue]) -> list[tuple[Issue, float]]:
    """(issue, cosine similarity) pairs, most similar first."""
    if not issues:
        return []
    # nomic-embed-text was trained with these task prefixes; using them improves retrieval.
    docs = [f"search_document: {i.level} {' '.join(sorted(i.services))} {i.template}"
            for i in issues]
    query, *vectors = embed.embed([f"search_query: {question}", *docs])
    scored = [(issue, embed.cosine(query, v)) for issue, v in zip(issues, vectors)]
    return sorted(scored, key=lambda p: p[1], reverse=True)


def relevant_issues(question: str, issues: list[Issue], k: int) -> list[Issue]:
    """The k issues closest in meaning to the question.

    Issues that look like prompt-injection attempts are left out: attacker-written
    text shouldn't win evidence slots just by matching common words (retrieval
    poisoning). They stay visible in the Privacy Report.
    """
    if k <= 0:
        return []
    candidates = [i for i in issues if not looks_like_injection(i.template)]
    return [issue for issue, _ in similarities(question, candidates)[:k]]

def gather_context(con, question: str):
    """Incident suspects + question-related issues, with example lines in time order."""
    issues = build_issues(store.rows_for_issues(con))
    suspects = rank_issues(issues)[:SUSPECTS]
    try:
        candidates = relevant_issues(question, issues, SUSPECTS + RELATED)
    except httpx.HTTPError:
        candidates = []  # embeddings unavailable: still answer from incident evidence
    taken = {id(i) for i in suspects}
    related = [i for i in candidates if id(i) not in taken][:RELATED]

    lines: list[tuple] = []
    for issue in [*suspects, *related]:
        for row in [*issue.examples, issue.last_example]:
            if row and row not in lines:
                lines.append(row)
    lines.sort(key=lambda r: r[0] or OLDEST)
    return suspects, related, lines

def prepare(con, question: str) -> tuple[list[dict], list[tuple]]:
    """Gather evidence and build a checked prompt. Raises PromptBlocked if unsafe."""
    suspects, related, lines = gather_context(con, question)
    messages = build_messages(question, suspects, related, lines)
    check_prompt("\n".join(m["content"] for m in messages))  # before: fails closed
    return messages, lines


def answer(con, question: str) -> Answer:
    """Complete answer in one go (used by the CLI and evals)."""
    messages, lines = prepare(con, question)
    checked = check_answer(llm.chat(messages), len(lines))  # after: fixes or withholds
    return Answer(text=checked.text, lines=lines, warnings=checked.warnings)


def stream_tokens(messages: list[dict], n_lines: int) -> Iterator[dict]:
    """Yield token events as the model writes, then one final guard-checked answer.

    The final event replaces the streamed text, because some checks (like
    citations) need the complete answer. Streaming stops early if the text so
    far looks unsafe, so it isn't shown while the model keeps writing.
    """
    text = ""
    for piece in llm.chat_stream(messages):
        text += piece
        if unsafe_partial(text):
            break  # leaving the loop also closes the connection to Ollama
        yield {"type": "token", "text": piece}
    checked = check_answer(text, n_lines)
    yield {"type": "final", "answer": checked.text, "warnings": checked.warnings}