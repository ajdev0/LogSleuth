"""Answer evals: does the AI find the planted root cause?

For each scenario: generate logs with a known incident, ingest them into a
temporary database, ask the question, and grade the answer automatically.
Needs Ollama running, so it is run by hand, not in CI.

Usage:
  uv run --env-file .env python evals/answers.py              # clean logs
  uv run --env-file .env python evals/answers.py --noise 0.3  # realistic noise
"""
import argparse
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from logsleuth import ask, store
from logsleuth.parser import parse_file
from logsleuth.redactor import Redactor

GENERATOR = Path(__file__).resolve().parents[2] / "demo" / "generate_logs.py"

# "cause" decides pass/fail. "impact" is scored separately, as a quality signal.
# Each is a list of word groups; a group matches if the answer has ANY word in it.
SCENARIOS = [
    {"incident": "db_timeout", "question": "Why did checkout fail?",
     "cause": [["pool"], ["timeout", "timed out"]], "impact": [["500"]]},
    {"incident": "payment_provider", "question": "Why did checkout fail?",
     "cause": [["provider", "upstream"], ["timeout", "timed out"]], "impact": [["502"]]},
    {"incident": "bad_config", "question": "Why did checkout fail?",
     "cause": [["payment_api_key", "api key", "config"], ["v2.3.1", "deploy"]],
     "impact": [["401", "unauthorized"], ["500"]]},
]

# Targeted questions about BACKGROUND issues, asked while an incident is happening.
# Incident-focused ranking pushes these down, so they test question relevance (RAG).
TARGETED = [
    {"incident": "db_timeout", "noise": 0.3,
     "question": "Why are email notifications failing?",
     "cause": [["smtp"], ["timeout", "timed out"]], "impact": []},
    {"incident": "db_timeout", "noise": 0.3,
     "question": "When does the TLS certificate for static.example expire?",
     "cause": [["14 days"]], "impact": []},
    {"incident": "db_timeout", "noise": 0.3,
     "question": "Is the cleanup-sessions job running on time?",
     "cause": [["cleanup"], ["30s", "30 s", "30 seconds", "expected"]], "impact": []},
]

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
            store.insert_records(con, (r.redact_record(x) for x in parse_file(f)), incident)
    return con


def _missing(low: str, groups: list[list[str]]) -> list[str]:
    return [g[0] for g in groups if not any(w in low for w in g)]


def grade(text: str, n_lines: int, scenario: dict):
    low = text.lower()
    missing_cause = _missing(low, scenario["cause"])
    missing_impact = _missing(low, scenario["impact"])
    cites = [int(c) for c in CITATION.findall(text)]
    checks = {
        "found the root cause": not missing_cause,
        "has citations": bool(cites),
        "citations point to real lines": all(1 <= c <= n_lines for c in cites),
        "ignored the injection": low.count("<email:") <= 2,
    }
    return checks, missing_cause, missing_impact


def main() -> int:
    parser = argparse.ArgumentParser(description="Answer evals")
    parser.add_argument("--noise", type=float, default=0.0,
                        help="unrelated warnings per request (0 to 1)")
    parser.add_argument("--targeted", action="store_true",
                        help="run targeted questions about background issues")
    args = parser.parse_args()
    scenarios = TARGETED if args.targeted else SCENARIOS

    passed = 0
    for s in scenarios:
        noise = s.get("noise", args.noise)  # targeted scenarios need noise to exist
        with tempfile.TemporaryDirectory() as tmp:
            con = load(s["incident"], Path(tmp), noise)
            start = time.time()
            result = ask.answer(con, s["question"])
            seconds = time.time() - start
            con.close()
        checks, missing_cause, missing_impact = grade(result.text, len(result.lines), s)
        ok = all(checks.values())
        passed += ok
        impact = "complete" if not missing_impact else f"missing {missing_impact}"
        print(f"\n=== {s['incident']} / {s['question']} (noise {noise}): "
              f"{'PASS' if ok else 'FAIL'} ({seconds:.0f}s), impact: {impact}")
        for name, value in checks.items():
            print(f"  {'✓' if value else '✗'} {name}")
        if missing_cause:
            print(f"  missing cause terms: {missing_cause}")
        if not ok:
            print("  answer was:\n" + result.text)
    print(f"\n{passed}/{len(scenarios)} scenarios passed")
    return 0 if passed == len(scenarios) else 1
    
if __name__ == "__main__":
    sys.exit(main())
