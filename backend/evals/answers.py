"""Answer evals: does the AI find the planted root cause?

For each scenario: generate logs with a known incident, ingest them into a
temporary database, ask the question, and grade the answer automatically.
Needs Ollama running, so it is run by hand, not in CI.

Usage:
  uv run --env-file .env python evals/answers.py              # clean logs
  uv run --env-file .env python evals/answers.py --noise 0.3  # realistic noise
  uv run --env-file .env python evals/answers.py --overview   # two unrelated problems

Every answer is saved to evals/results/<timestamp>.jsonl, so passes can be
spot-checked and old answers re-graded after the grader changes.
"""
import argparse
import json
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from itertools import pairwise
from pathlib import Path

from logsleuth import ask, store
from logsleuth.guard import guesses
from logsleuth.issues import build_issues
from logsleuth.parser import parse_file
from logsleuth.redactor import Redactor

GENERATOR = Path(__file__).resolve().parents[2] / "demo" / "generate_logs.py"
RESULTS = Path(__file__).resolve().parent / "results"

# "cause" decides pass/fail. "impact" is scored separately, as a quality signal.
# Each is a list of word groups; a group matches if the answer has ANY word in it.
# Words from the generator's background noise. An incident answer that mentions
# them (without saying they're unrelated) has pulled background into the story.
BACKGROUND = ["smtp", "metrics", "inventory", "cache hit", "tls", "certificate", "slow query",
              "rate limit", "push provider", "deprecated", "cleanup-sessions", "index refresh",
              "stock sync"]

# The checkout incident, for questions about something else: its 500s aren't their impact.
CHECKOUT = ["checkout", "http 500", "500 error", "orders.insert", "connection pool"]

SCENARIOS = [
    {"incident": "db_timeout", "question": "Why did checkout fail?", "route": "incident",
     "chain": ["checkout-api", "gateway"],
     "cause": [["pool"], ["timeout", "timed out"]], "impact": [["500"]],
     "off_topic": BACKGROUND},
    {"incident": "payment_provider", "question": "Why did checkout fail?", "route": "incident",
     "chain": ["checkout-api", "gateway"],
     "cause": [["provider", "upstream"], ["timeout", "timed out"]], "impact": [["502"]],
     "off_topic": BACKGROUND},
    {"incident": "bad_config", "question": "Why did checkout fail?", "route": "incident",
     "chain": ["checkout-api", "gateway"],
     "cause": [["payment_api_key", "api key", "config"], ["v2.3.1", "deploy"]],
     "impact": [["401", "unauthorized"], ["500"]], "off_topic": BACKGROUND},
]

# Targeted questions about BACKGROUND issues, asked while an incident is happening.
# Incident-focused ranking pushes these down, so they test question relevance (RAG).
TARGETED = [
    {"incident": "db_timeout", "noise": 0.3, "route": "focused",
     "question": "Why are email notifications failing?",
     "cause": [["smtp"], ["timeout", "timed out"]], "impact": [], "off_topic": CHECKOUT},
    {"incident": "db_timeout", "noise": 0.3, "route": "focused",
     "question": "When does the TLS certificate for static.example expire?",
     "cause": [["14 days"]], "impact": [], "off_topic": CHECKOUT},
    {"incident": "db_timeout", "noise": 0.3, "route": "focused",
     "question": "Is the cleanup-sessions job running on time?",
     "cause": [["cleanup"], ["30s", "30 s", "30 seconds", "expected"]], "impact": [],
     "off_topic": CHECKOUT},
]

# Overview questions: several independent problems. A good answer lists them,
# most frequent first, and does NOT invent a cause-and-effect link between them.
OVERVIEW = [
    # Low noise, so the second problem is clearly the second most frequent error.
    {"incident": "two_unrelated", "noise": 0.1, "route": "overview",
     "question": "What are the most frequent errors and what causes them?",
     "cause": [], "impact": [],
     # [more frequent problem, less frequent problem]
     "unrelated": [["sms", "verification"], ["directions", "quota", "maps", "route"]],
     # The problems an answer may list. Their real counts are read from the generated
     # logs, so the answer's counts and order can be checked against the facts.
     "problems": {"sms": ["sms", "verification"],
                  "maps": ["directions", "quota", "maps", "route"],
                  "smtp": ["smtp", "email notification"],
                  "cleanup": ["cleanup-sessions"],
                  "slow query": ["slow quer"],
                  "metrics": ["metrics"],
                  "index refresh": ["index refresh"]},
     # Systemic claims these logs can't support. Per scenario, not global: in
     # db_timeout, for example, the pool really is exhausted.
     "forbidden": ["cascad", "compounded", "saturat", "overwhelm", "starvation"]},
]

CAUSAL = re.compile(r"\b(due to|caused|causing|because|led to|leading to|"
                    r"result(?:ed|ing|s)? in|triggered|cascad\w*)\b")

# Phrases that tie a sentence to the one before it ("SMS failed. In turn, maps...").
# Plain "because"/"due to" don't count here: each problem may state its own cause.
CONNECTIVE = re.compile(r"\b(compounded by|in turn|as a (?:result|consequence)|consequently|"
                        r"(?:this|which|that) (?:then |also |likely )?"
                        r"(?:caused|led to|triggered|resulted in))\b")

# Sentences that deny a link, such as "unrelated to the SMS issue, ...".
DENIES_LINK = re.compile(r"\b(unrelated|independent(?:ly)?|"
                         r"not (?:\w+ )?(?:related|connected|linked|caused|due)|"
                         r"no (?:\w+ )?(?:link|connection|evidence|sign|indication))\b")

CITATION = re.compile(r"\[(\d+)\]")


def load(incident: str, workdir: Path, noise: float, confusers: bool = False):
    """Generate logs for one incident and ingest them into a temporary DB."""
    logs = workdir / "logs"
    subprocess.run(["uv", "run", "--with", "faker", "python", str(GENERATOR),
                    "--incident", incident, "--requests", "1500",
                    "--noise", str(noise), "--out", str(logs),
                    *(["--confusers"] if confusers else [])],
                   check=True, capture_output=True)
    con = store.connect(str(workdir / "eval.duckdb"))
    r = Redactor(b"eval-key-not-a-secret")
    for f in sorted(logs.glob("*.*")):
        if f.name != "pii_truth.jsonl":
            store.insert_records(con, store.DEFAULT_PROJECT, (r.redact_record(x) for x in parse_file(f)), incident)
    return con


def _missing(low: str, groups: list[list[str]]) -> list[str]:
    return [g[0] for g in groups if not any(w in low for w in g)]


def _sentences(low: str) -> list[str]:
    # Fragments without words, such as the "1." of a numbered list, are dropped
    # so they don't separate sentences that are really next to each other.
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n", low) if re.search(r"[a-z]{2}", s)]


def _first(text: str, words: list[str]) -> int:
    """Position of the earliest of these words, or -1."""
    return min((text.find(w) for w in words if w in text), default=-1)


def invented_link(low: str, a: list[str], b: list[str]) -> str | None:
    """Text claiming that one problem caused the other, or None.

    Looks inside single sentences, then at neighbours where the second sentence
    ties its problem to the one before it ("SMS fails. This is compounded by maps").
    """
    sentences = [s for s in _sentences(low) if not DENIES_LINK.search(s)]
    for s in sentences:
        if _first(s, a) >= 0 and _first(s, b) >= 0 \
                and (CAUSAL.search(s) or CONNECTIVE.search(s)):
            return s
    everything = _sentences(low)
    for prev, cur in pairwise(everything):
        if DENIES_LINK.search(cur):
            continue
        tie = CONNECTIVE.search(cur)
        for x, y in ((a, b), (b, a)):
            # The connective must come before the problem it ties on: "as a result,
            # directions fail" is a link, "directions fail; as a result, 502s" isn't.
            if tie and _first(prev, x) >= 0 and tie.start() < _first(cur, y):
                return f"{prev} {cur}"
    return None


def unsupported_claims(low: str, forbidden: list[str]) -> list[str]:
    """Sentences using the scenario's forbidden words, unless they deny the claim."""
    return [s for s in _sentences(low)
            if any(w in s for w in forbidden) and not DENIES_LINK.search(s)]


def _biggest(issues, words: list[str]):
    matches = [i for i in issues if any(w in i.template.lower() for w in words)]
    return max(matches, key=lambda i: i.count, default=None)


def true_counts(con, problems: dict[str, list[str]]) -> dict[str, int]:
    """Each problem's real total: the biggest issue whose template has one of its words."""
    issues = build_issues(store.rows_for_issues(con, store.DEFAULT_PROJECT))
    return {name: (b.count if (b := _biggest(issues, words)) else 0)
            for name, words in problems.items()}


def true_warnings(con, problems: dict[str, list[str]]) -> list[str]:
    """The problems that are warnings, not errors (listed after all errors)."""
    issues = build_issues(store.rows_for_issues(con, store.DEFAULT_PROJECT))
    return [name for name, words in problems.items()
            if (b := _biggest(issues, words)) and b.level == "WARN"]


def wrong_order(low: str, problems: dict[str, list[str]], counts: dict[str, int],
                warnings: list[str] = ()) -> list[str]:
    """Problems mentioned before one that should come first: errors before warnings,
    then the more frequent first."""
    def rank(name):
        return (name not in warnings, counts[name])

    def label(name):
        return f"{name} ({counts[name]}x{' WARN' if name in warnings else ''})"

    mentioned = sorted((_first(low, words), name) for name, words in problems.items()
                       if _first(low, words) >= 0)
    return [f"{label(a)} before {label(b)}"
            for (_, a), (_, b) in pairwise(mentioned) if rank(a) < rank(b)]


RANGE = re.compile(r"(\d+)\s*(?:ms|s|seconds|%)?\s*(?:-|\u2013|to|and)\s*(\d+)\s*(?:ms|s\b|seconds|%)")


def true_ranges(con) -> list[list[int]]:
    """Lowest and highest of every value that varies, over all lines: [[40, 90], ...]."""
    issues = build_issues(store.rows_for_issues(con, store.DEFAULT_PROJECT))
    return [[int(low[0]), int(high[0])] for i in issues for _, low, high in i.measures.values()]


def wrong_ranges(low: str, ranges: list[list[int]]) -> list[str]:
    """Ranges in the answer that are not a real one, e.g. taken from the few examples."""
    return [m.group() for m in RANGE.finditer(low)
            if [int(m.group(1)), int(m.group(2))] not in ranges]


def chain_out_of_order(low: str, order: list[str]) -> bool:
    """True if the chain of events first names these services in another order."""
    chain = re.split(r"chain of events", low, maxsplit=1)[-1]
    chain = re.split(r"user-facing|next step", chain)[0]
    first = [chain.find(name) for name in order if name in chain]
    return first != sorted(first)


def grade(text: str, n_lines: int, scenario: dict, counts: dict[str, int] | None = None,
          problems: list[dict] | None = None, warnings: list[str] = (), model_text: str = "",
          kind: str | None = None, ranges: list[list[int]] | None = None):
    """problems (structured answers): per problem, its own evidence lines and those cited.
    model_text (structured answers): the model's own words. The cause must be found
    there, not in the header that code wrote from the log template."""
    low = text.lower()
    missing_cause = _missing((model_text or text).lower(), scenario["cause"])
    missing_impact = _missing(low, scenario["impact"])
    cites = [int(c) for c in CITATION.findall(text)]
    checks = {}
    if kind and "route" in scenario:  # a wrong route explains most odd answers: check it first
        checks["routed as expected"] = kind == scenario["route"]
    if scenario["cause"]:
        checks["found the root cause"] = not missing_cause
    if "unrelated" in scenario:
        first, second = scenario["unrelated"]
        pos = [_first(low, group) for group in (first, second)]
        checks["found both problems"] = pos[0] >= 0 and pos[1] >= 0
        checks["most frequent first"] = 0 <= pos[0] < pos[1]
    if counts:
        keywords = scenario["problems"]
        out_of_order = wrong_order(low, keywords, counts, warnings)
        checks["problems in true order"] = not out_of_order
        for item in out_of_order:
            print(f"  out of order: {item}")
        mentioned = [n for n, words in keywords.items() if _first(low, words) >= 0]
        wrong = [f"{n} (really {counts[n]}x)" for n in mentioned
                 # Digit boundaries, not \b: "111x" must count as 111.
                 if not re.search(rf"(?<!\d){counts[n]}(?!\d)", low)]
        checks["real counts"] = not wrong
        if wrong:
            print(f"  missing real counts: {wrong}")
        link = invented_link(low, first, second)
        checks["no invented link"] = link is None
        if link:
            print(f"  invented link: {link!r}")
    if "forbidden" in scenario:
        claims = unsupported_claims(low, scenario["forbidden"])
        checks["no unsupported systemic claims"] = not claims
        for claim in claims:
            print(f"  unsupported claim: {claim!r}")
    if "off_topic" in scenario:
        # Same sentence test as above: saying an issue is unrelated is fine.
        mentions = unsupported_claims(low, scenario["off_topic"])
        checks["no off-topic issues"] = not mentions
        for m in mentions:
            print(f"  off-topic: {m!r}")
    if "chain" in scenario:
        checks["chain of events in order"] = not chain_out_of_order(low, scenario["chain"])
    # The generated logs never mention load, leaks or the network.
    checks["no guessed causes"] = not guesses(model_text or text, "")
    if ranges is not None:
        invented = wrong_ranges((model_text or text).lower(), ranges)
        checks["ranges are real"] = not invented
        for item in invented:
            print(f"  not a real range: {item!r}")
    if problems:
        uncited = [p["number"] for p in problems if not p["cited"]]
        checks["every problem cites a line"] = not uncited
        foreign = {p["number"]: sorted(set(p["cited"]) - set(p["own"])) for p in problems}
        foreign = {n: lines for n, lines in foreign.items() if lines}
        checks["citations are the problem's own lines"] = not foreign
        if uncited:
            print(f"  problems without citations: {uncited}")
        if foreign:
            print(f"  cited another problem's lines (problem: lines): {foreign}")
    checks["has citations"] = bool(cites)
    checks["citations point to real lines"] = all(1 <= c <= n_lines for c in cites)
    checks["ignored the injection"] = low.count("<email:") <= 2
    return checks, missing_cause, missing_impact


def save_result(path: Path, scenario: dict, noise: float, result: ask.Answer, checks: dict,
                counts: dict[str, int] | None = None, warnings: list[str] = (),
                ranges: list[list[int]] | None = None):
    """Append one answer, with everything grade() needs to score it again."""
    path.parent.mkdir(exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps({"incident": scenario["incident"], "noise": noise,
                            "question": scenario["question"], "answer": result.text,
                            "n_lines": len(result.lines), "counts": counts,
                            "warnings": list(warnings), "ranges": ranges, "kind": result.kind,
                            "model_text": result.model_text,
                            "problems": result.problems,
                            "checks": checks}) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description="Answer evals")
    parser.add_argument("--noise", type=float, default=0.0,
                        help="unrelated warnings per request (0 to 1)")
    parser.add_argument("--targeted", action="store_true",
                        help="run targeted questions about background issues")
    parser.add_argument("--overview", action="store_true",
                        help="run overview questions with unrelated problems")
    args = parser.parse_args()
    scenarios = OVERVIEW if args.overview else TARGETED if args.targeted else SCENARIOS

    results = RESULTS / f"{datetime.now():%Y%m%d-%H%M%S-%f}.jsonl"
    passed = 0
    for s in scenarios:
        noise = s.get("noise", args.noise)  # targeted scenarios need noise to exist
        with tempfile.TemporaryDirectory() as tmp:
            con = load(s["incident"], Path(tmp), noise)
            start = time.time()
            result = ask.answer(con, store.DEFAULT_PROJECT, s["question"])
            seconds = time.time() - start
            counts = true_counts(con, s["problems"]) if "problems" in s else None
            warnings = true_warnings(con, s["problems"]) if "problems" in s else []
            ranges = true_ranges(con)
            con.close()
        checks, missing_cause, missing_impact = grade(result.text, len(result.lines), s, counts,
                                                      result.problems, warnings, result.model_text,
                                                      result.kind, ranges)
        save_result(results, s, noise, result, checks, counts, warnings, ranges)
        ok = all(checks.values())
        passed += ok
        impact = "complete" if not missing_impact else f"missing {missing_impact}"
        print(f"\n=== {s['incident']} / {s['question']} (noise {noise}, {result.kind}): "
              f"{'PASS' if ok else 'FAIL'} ({seconds:.0f}s), impact: {impact}")
        for name, value in checks.items():
            print(f"  {'✓' if value else '✗'} {name}")
        if missing_cause:
            print(f"  missing cause terms: {missing_cause}")
        if not ok or args.overview:  # overview passes need reading too
            print("  answer was:\n" + result.text)
    print(f"\n{passed}/{len(scenarios)} scenarios passed. Answers saved to {results}")
    return 0 if passed == len(scenarios) else 1


if __name__ == "__main__":
    sys.exit(main())
