"""Answer a question about the logs: gather evidence, check it, ask the model.

Evidence is hybrid retrieval:
  incident suspects  ranked by severity and timing (what broke, and when)
  related issues     ranked by similarity in meaning to the question (RAG)
"""
import json
import math
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx

from logsleuth import embed, llm, store
from logsleuth.guard import (
    check_answer,
    check_prompt,
    check_scope,
    looks_like_injection,
    unsafe_partial,
)
from logsleuth.issues import Issue, current_issues, merge_shared_requests
from logsleuth.prompt import build_messages, issue_rows, own_lines, question_kind, stamp

OLDEST = datetime.min.replace(tzinfo=UTC)

# An issue that first appears from 2 minutes before to 30 seconds after the
# incident starts is a suspect ("what changed right when it broke?").
ONSET_BEFORE, ONSET_AFTER = timedelta(minutes=2), timedelta(seconds=30)
LEVEL_WEIGHT = {"FATAL": 100, "ERROR": 10, "WARN": 5}
TIMING_BONUS = 50
SUSPECTS, RELATED = 5, 3  # evidence budget: small models can only read so much
OVERVIEW_TOP = 5  # problems listed for overview questions
ERROR_LEVELS = ("ERROR", "FATAL")


@dataclass
class Answer:
    text: str
    lines: list[tuple]  # the numbered evidence lines, so citations like [3] can be shown
    warnings: list[str] = field(default_factory=list)  # what the output guard changed
    # Overview answers: per problem, its own evidence lines and the ones the model cited.
    problems: list[dict] = field(default_factory=list)
    kind: str = "incident"  # the answer format the router chose: check it first if odd
    model_text: str = ""    # structured answers: only the model's own words, for grading


@dataclass
class Prepared:
    """Everything needed to ask the model, built before any answer starts."""
    kind: str               # "overview", "focused" or "incident"
    messages: list[dict]
    lines: list[tuple]
    problems: list[Issue]   # overview: the listed problems; focused: the one issue
    onset: datetime | None = None


# Overview replies must have this shape. Code writes the counts, times and order;
# the model only gives each problem's cause and at least one citation.
OVERVIEW_SCHEMA = {
    "type": "object",
    "properties": {"problems": {"type": "array", "items": {
        "type": "object",
        "properties": {"number": {"type": "integer"},
                       "cause": {"type": "string"},
                       "citations": {"type": "array", "items": {"type": "integer"},
                                     "minItems": 1}},
        "required": ["number", "cause", "citations"]}}},
    "required": ["problems"],
}

    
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


def phase(issue: Issue, onset: datetime | None) -> str:
    """When an issue started, relative to the incident. Empty if unknown.

    Uses the same window as the timing bonus: from 2 minutes before to 30 s after onset.
    """
    if not onset or not issue.first_seen:
        return ""
    if issue.first_seen < onset - ONSET_BEFORE:
        return "background"  # was already happening, so it can't be what changed
    if issue.first_seen <= onset + ONSET_AFTER:
        return "started with the incident"
    return "started after the incident began"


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

def _overview(con, project: str) -> list[Issue]:
    """The most frequent distinct problems, counted and sorted in code.

    Counting and sorting are facts, so code does them; the model only explains.
    Duplicates of the same failing requests are folded together first. Errors
    come first by count, as the question asks about errors; warnings fill any
    remaining slots, still labeled WARN.
    """
    issues = current_issues(con, project)
    merged = merge_shared_requests(issues)
    ranked = sorted(merged, key=lambda i: (i.level in ERROR_LEVELS, i.count), reverse=True)
    return ranked[:OVERVIEW_TOP]


def choose_kind(question: str, best: Issue | None) -> str:
    """The one place that picks the answer format.

    overview  the wording asks about problems in general ("most frequent errors")
    focused   the issue closest to the question was already there before the
              incident (background), e.g. "Why are email notifications failing?"
    incident  everything else, e.g. "Why did checkout fail?"
    """
    if question_kind(question) == "overview":
        return "overview"
    if best is not None and best.phase == "background":
        return "focused"
    return "incident"


LINKED_REQUESTS = 3  # request IDs followed to find lines that share them


def linked_rows(con, project: str, issue: Issue) -> list[tuple]:
    """Lines from other services that share request IDs with this issue.

    These are the only links the logs themselves prove, so they're the only
    other evidence a focused answer gets.
    """
    rows = []
    for rid in sorted(issue.request_ids)[:LINKED_REQUESTS]:
        rows += [r for r in store.trace(con, project, rid) if r[1] not in issue.services]
    return rows


def gather_context(con, project: str, question: str):
    """Pick the answer format, then the issues and example lines (in time order) for it.

    Returns (kind, suspects, related, lines, onset). Overview questions get the top
    problems by count. Focused questions get only the issue asked about, plus lines
    from the same requests. Incident questions get suspects (severity and timing)
    and issues related to the question, each labeled with when it started.
    """
    onset, extra = None, []
    if question_kind(question) == "overview":
        kind, suspects, related = "overview", _overview(con, project), []
    else:
        issues = current_issues(con, project)
        onset = incident_onset(issues)
        for issue in issues:
            issue.phase = phase(issue, onset)
        try:
            candidates = relevant_issues(question, issues, SUSPECTS + RELATED)
        except httpx.HTTPError:
            candidates = []  # embeddings unavailable: still answer from incident evidence
        kind = choose_kind(question, candidates[0] if candidates else None)
        if kind == "focused":
            suspects, related = candidates[:1], []
            extra = linked_rows(con, project, suspects[0])
        else:
            suspects = rank_issues(issues)[:SUSPECTS]
            taken = {id(i) for i in suspects}
            related = [i for i in candidates if id(i) not in taken][:RELATED]

    lines: list[tuple] = []
    for issue in [*suspects, *related]:
        for row in issue_rows(issue):  # one example per duplicate shows its impact (HTTP status)
            if row not in lines:
                lines.append(row)
    lines += [r for r in extra if r not in lines]
    lines.sort(key=lambda r: r[0] or OLDEST)
    return kind, suspects, related, lines, onset

def prepare(con, project: str, question: str) -> Prepared:
    """Gather evidence and build a checked prompt. Raises PromptBlocked or ScopeError if unsafe."""
    kind, suspects, related, lines, onset = gather_context(con, project, question)
    check_scope(project, lines, [*suspects, *related])  # the last step before the prompt
    messages = build_messages(question, suspects, related, lines, onset, kind)
    check_prompt("\n".join(m["content"] for m in messages))  # before: fails closed
    return Prepared(kind, messages, lines, suspects if kind != "incident" else [], onset)


def focused_schema(allowed: list[int]) -> dict:
    """Reply shape for focused answers. Citations are an enum of the lines shown, which
    are only the issue's own and those sharing its requests: nothing else can be cited."""
    return {
        "type": "object",
        "properties": {"explanation": {"type": "string"},
                       "citations": {"type": "array", "items": {"type": "integer", "enum": allowed},
                                     "minItems": 1}},
        "required": ["explanation", "citations"],
    }


def render_focused(issue: Issue, lines: list[tuple], onset: datetime | None, reply: str):
    """Write the focused answer: the issue's facts from code, the explanation from the model.

    Returns the text, the citation check ({own, cited}) and the model's own words.
    """
    try:
        data = json.loads(reply)
    except ValueError:
        data = {}
    data = data if isinstance(data, dict) else {}
    allowed = set(range(1, len(lines) + 1))
    cited = [c for c in data.get("citations", []) if isinstance(c, int) and c in allowed]
    explanation = str(data.get("explanation", "")).strip() or "The model gave no explanation."
    services = ", ".join(sorted(issue.services)) or "unknown service"
    text = (f"**`{issue.template}`**\n"
            f"{issue.count}× {issue.level} in {services}, first seen {stamp(issue.first_seen)}, "
            f"last seen {stamp(issue.last_seen)} (UTC)")
    if issue.ranges:
        text += f"\nAcross all {issue.count} lines: {', '.join(issue.ranges)}"
    if issue.phase == "background" and onset:
        text += (f"\nBackground: already happening since {stamp(issue.first_seen)}, before the "
                 f"incident that started {stamp(onset)}")
    text += f"\n\n{explanation} {''.join(f'[{c}]' for c in cited)}".rstrip()
    check = {"number": 1, "own": list(range(1, len(lines) + 1)), "cited": cited}
    return text, [check], explanation


def _causes(reply: str) -> dict[int, dict]:
    """The model's JSON reply as {problem number: item}; nothing if it isn't valid."""
    try:
        items = json.loads(reply).get("problems", [])
    except (ValueError, AttributeError):
        return {}
    return {i["number"]: i for i in items
            if isinstance(i, dict) and isinstance(i.get("number"), int)}


def render_overview(problems: list[Issue], lines: list[tuple], reply: str):
    """Write the overview answer: facts from code, each cause and citation from the model.

    Returns the text and, per problem, its own lines and the lines the model cited.
    """
    causes = _causes(reply)
    parts, checks = [], []
    for n, issue in enumerate(problems, 1):
        item = causes.get(n, {})
        cited = [c for c in item.get("citations", []) if isinstance(c, int)]
        cause = str(item.get("cause", "")).strip() or "The model gave no cause."
        services = ", ".join(sorted(issue.services)) or "unknown service"
        text = (f"**{n}. `{issue.template}`**\n"
                f"{issue.count}× {issue.level} in {services}, first seen {stamp(issue.first_seen)}, "
                f"last seen {stamp(issue.last_seen)} (UTC)")
        for d in issue.also_seen_in:
            text += (f"\nSame requests also logged by {', '.join(sorted(d.services))} "
                     f"({d.count}×): `{d.template}`")
        text += f"\nLikely cause: {cause} {''.join(f'[{c}]' for c in cited)}".rstrip()
        parts.append(text)
        checks.append({"number": n, "own": own_lines(issue, lines), "cited": cited})
    return "\n\n".join(parts), checks


def _evidence(lines: list[tuple]) -> str:
    return "\n".join(r[3] for r in lines)


def _complete(p: Prepared) -> Answer:
    model_text = ""
    if p.kind == "overview":
        reply = llm.chat(p.messages, schema=OVERVIEW_SCHEMA)
        text, problems = render_overview(p.problems, p.lines, reply)
        model_text = "\n".join(i.get("cause", "") for i in _causes(reply).values())
    elif p.kind == "focused":
        schema = focused_schema(list(range(1, len(p.lines) + 1)))
        reply = llm.chat(p.messages, schema=schema)
        text, problems, model_text = render_focused(p.problems[0], p.lines, p.onset, reply)
    else:
        text, problems = llm.chat(p.messages), []
    checked = check_answer(text, len(p.lines), _evidence(p.lines))  # after: fixes or withholds
    return Answer(text=checked.text, lines=p.lines, warnings=checked.warnings, problems=problems,
                  kind=p.kind, model_text=model_text)


def answer(con, project: str, question: str) -> Answer:
    """Complete answer in one go (used by the CLI and evals)."""
    return _complete(prepare(con, project, question))


def stream_answer(p: Prepared) -> Iterator[dict]:
    """Answer events for the UI. Overview and focused answers are JSON until code renders
    them, so they arrive whole as one final event; incident answers stream word by word."""
    if p.kind in ("overview", "focused"):
        result = _complete(p)
        yield {"type": "final", "answer": result.text, "warnings": result.warnings}
    else:
        yield from stream_tokens(p.messages, len(p.lines), _evidence(p.lines))


def stream_tokens(messages: list[dict], n_lines: int,
                  evidence: str | None = None) -> Iterator[dict]:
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
    checked = check_answer(text, n_lines, evidence)
    yield {"type": "final", "answer": checked.text, "warnings": checked.warnings}