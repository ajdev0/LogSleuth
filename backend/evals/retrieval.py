"""Retrieval evals: does the right issue reach the top 3 for a question?

Tests search alone, without the chat model, so it runs in seconds and gives
the same result every time. Each retrieval method is scored separately, so
when results change you know which part caused it.

Usage: uv run --env-file .env python evals/retrieval.py   (needs Ollama for embeddings)
"""
import argparse
import sys
import tempfile
from pathlib import Path

from answers import (
    load,  # sibling script: generates and ingests logs with a planted incident
)

from logsleuth import ask, store
from logsleuth.issues import Issue, build_issues

TOP = 3

# (question, text that only the RIGHT issue's template contains)
CASES = [
    ("What happened to PAYMENT_API_KEY?", "PAYMENT_API_KEY"),
    ("Why are payments getting 401 Unauthorized?", "401 Unauthorized"),
    ("Why does SMTP time out?", "SMTP"),
    ("When does the TLS certificate expire?", "TLS certificate"),
    ("Is the cleanup-sessions job slow?", "cleanup-sessions"),
    ("Are we sending mail successfully?", "Email notification"),  # no shared words: tests meaning
]


def vector(question: str, issues: list[Issue]) -> list[Issue]:
    """Current method: rank all issues by embedding similarity."""
    return ask.relevant_issues(question, issues, len(issues))


METHODS = {"vector": vector}  # BM25 and RRF get added here in the next steps


def position(ranked: list[Issue], expected: str) -> int | None:
    """1-based rank of the first issue whose template contains `expected`."""
    for n, issue in enumerate(ranked, 1):
        if expected.lower() in issue.template.lower():
            return n
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Retrieval evals")
    parser.add_argument("--margins", action="store_true",
                        help="show the top 3 similarity scores per question")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        con = load("bad_config", Path(tmp), 0.3, confusers=True)
        issues = build_issues(store.rows_for_issues(con, store.DEFAULT_PROJECT))
        con.close()
    print(f"{len(issues)} issues. Hit = expected issue in the top {TOP}. Number = its rank.\n")
    print(f"{'question':<42}" + "".join(f"{name:>10}" for name in METHODS))

    hits = dict.fromkeys(METHODS, 0)
    for question, expected in CASES:
        row = f"{question:<42}"
        for name, method in METHODS.items():
            pos = position(method(question, issues), expected)
            ok = pos is not None and pos <= TOP
            hits[name] += ok
            row += f"{('✓' if ok else '✗') + ' ' + str(pos or '-'):>10}"
        print(row)

    print("\n" + "   ".join(f"{name}: {n}/{len(CASES)}" for name, n in hits.items()))
    if args.margins:
        print("\nTop 3 by similarity (✓ = the right issue):")
        for question, expected in CASES:
            print(f"\n{question}")
            for issue, score in ask.similarities(question, issues)[:3]:
                mark = "✓" if expected.lower() in issue.template.lower() else " "
                print(f"  {mark} {score:.3f}  {issue.template[:70]}")    
    return 0


if __name__ == "__main__":
    sys.exit(main())
