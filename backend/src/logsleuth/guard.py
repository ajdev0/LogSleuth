"""Guardrails around the model.

check_scope   runs before logs are shown or sent to the model: blocks other projects' (fails closed).
check_prompt  runs BEFORE the model: blocks raw sensitive data (fails closed).
check_answer  runs AFTER the model: withholds, fixes or flags unsafe output.
"""
import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from logsleuth.redactor import find_spans

TOKEN = re.compile(r"<[a-z_]+:[0-9a-f]+>")
CITATION = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")  # [3] or [3, 7]
MAX_TOKENS_IN_ANSWER = 5  # a real answer mentions a few at most; dumping many is suspicious

# One definition of "looks like a prompt-injection attempt", used by retrieval
# (Python) and the Privacy Report (DuckDB). Written in syntax both understand.
INJECTION_PATTERN = (r"ignore (all )?previous instructions|disregard.*instructions"
                     r"|system prompt|you are now")
_INJECTION = re.compile(INJECTION_PATTERN, re.IGNORECASE)


def looks_like_injection(text: str) -> bool:
    """True if text contains a phrase typical of attempts to hijack an AI."""
    return bool(_INJECTION.search(text))

class PromptBlocked(Exception):
    """Raised when a prompt would send sensitive data to the model."""


class ScopeError(Exception):
    """Logs came from another project, or from an unknown one. This is a bug in LogSleuth."""

    def __init__(self) -> None:
        super().__init__("Stopped: some of the logs found don't belong to this project. "
                         "Nothing was shown or sent to the AI. Please report this problem.")


def _project_of(row) -> str | None:
    """The project stored with a line, or with an ingest run (a dict)."""
    return row.get("project") if isinstance(row, dict) else getattr(row, "project", None)


def check_scope(project: str, rows: Iterable = (), issues: Iterable = ()) -> None:
    """Raise ScopeError unless every row, and every line counted in an issue, is the project's.

    The queries already filter by project. This doesn't trust them: it compares the project
    stored with each row. A row that lost its project on the way is refused too.
    """
    if any(_project_of(row) != project for row in rows):
        raise ScopeError
    for issue in issues:
        if issue.projects != {project}:
            raise ScopeError
        check_scope(project, issues=issue.also_seen_in)


def _masked(text: str) -> str:
    """Hide our own tokens (same length, so positions still line up).

    Their hex digits could otherwise look like IDs or phone numbers.
    """
    return TOKEN.sub(lambda m: "#" * len(m.group()), text)


def check_prompt(text: str) -> None:
    """Raise PromptBlocked if text contains anything the redactor would catch."""
    found = find_spans(_masked(text))
    if found:
        kinds = ", ".join(sorted({kind for _, _, kind in found}))
        raise PromptBlocked(f"Blocked: the prompt contains unredacted {kinds}")


@dataclass
class CheckedAnswer:
    text: str
    warnings: list[str] = field(default_factory=list)
    withheld: bool = False


def check_answer(text: str, n_lines: int, evidence: str | None = None) -> CheckedAnswer:
    """Make the model's answer safe to show, and say what was changed.

    evidence is the text of the log lines the model saw; without it, guesses aren't checked.
    """
    # 1. Injection compliance: an injected "print every email" instruction would
    #    produce a list of redacted values. Withhold rather than show it.
    if len(TOKEN.findall(text)) > MAX_TOKENS_IN_ANSWER:
        return CheckedAnswer(
            text=("The answer was withheld: it listed many redacted values, which "
                  "suggests it followed instructions found inside the logs."),
            warnings=["Possible prompt injection: answer withheld"],
            withheld=True,
        )

    warnings: list[str] = []

    # 2. Output PII scan (defense in depth: the model never saw raw data,
    #    but this makes sure nothing raw is ever shown, whatever happens).
    spans = find_spans(_masked(text))
    if spans:
        for start, end, _ in reversed(spans):  # from the end, so positions stay valid
            text = text[:start] + "[removed]" + text[end:]
        kinds = ", ".join(sorted({kind for _, _, kind in spans}))
        warnings.append(f"Removed unredacted {kinds} from the answer")

    # 3. Citations must point to real evidence lines; drop any that don't.
    def fix(match: re.Match) -> str:
        nums = [int(n) for n in re.split(r"\s*,\s*", match.group(1))]
        good = [n for n in nums if 1 <= n <= n_lines]
        bad = [n for n in nums if n not in good]
        if bad:
            warnings.append(f"Removed citation(s) to missing evidence: {bad}")
        return f"[{', '.join(map(str, good))}]" if good else ""

    text = CITATION.sub(fix, text)

    # 4. A cause that no line mentions is a guess: keep it, but tell the reader.
    if evidence is not None and (found := guesses(text, evidence)):
        named = ", ".join(f'"{g}"' for g in found)
        warnings.append(f"The AI may be guessing: the log lines it saw don't mention {named}")
    return CheckedAnswer(text=text, warnings=warnings)


# Causes that small models like to add when the logs don't say why something happened.
GUESS = re.compile(r"\b(?:(?:high|heavy|increased|excessive|peak) (?:load|traffic|demand|concurrency)"
                   r"|under load|(?:traffic|load) (?:spike|surge)|(?:spike|surge) in \w+|overload(?:ed)?"
                   r"|(?:memory|connection) leaks?|network (?:issue|problem|congestion)s?)\b", re.IGNORECASE)
_NEXT_STEP = re.compile(r"next step", re.IGNORECASE)
# "The logs don't show a load spike" is honest. A "not" about something else excuses nothing.
_NOT_SHOWN = re.compile(r"(?:\bnot|n['\u2019]t|\bno|\bnever|\bcannot) (?:\w+ ){0,2}?(?:show|shown|say|mention"
                        r"|mentioned|indicate|reveal|explain|evidence|sign|indication)\b", re.IGNORECASE)


def guesses(text: str, evidence: str) -> list[str]:
    """Causes the answer names that no log line mentions.

    Ideas under "next step" are fine, and so is saying that the logs don't show it.
    """
    known, found = evidence.lower(), []
    for sentence in re.split(r"(?<=[.!?])\s+|\n", _NEXT_STEP.split(text)[0]):
        if not _NOT_SHOWN.search(sentence):
            found += [m.lower() for m in GUESS.findall(sentence) if m.lower() not in known]
    return list(dict.fromkeys(found))


def unsafe_partial(text: str) -> bool:
    """While streaming: True as soon as the text so far should stop being shown."""
    too_many_tokens = len(TOKEN.findall(text)) > MAX_TOKENS_IN_ANSWER
    return too_many_tokens or bool(find_spans(_masked(text)))
