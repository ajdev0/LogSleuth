"""PII redaction benchmark.

Runs the redactor over the demo logs and compares the result with the
answer key (pii_truth.jsonl) written by demo/generate_logs.py.

Metrics:
  recall        share of planted values that did NOT leak (the one that matters most)
  wrong label   caught, but labeled as the wrong type (hurts the Privacy Report, not privacy)
  extras        redactions with no planted value (over-redaction, which hurts readability)

Exits with code 1 if recall drops below MIN_RECALL, so CI blocks the change.

Usage:
  uv run python benchmarks/pii.py            # summary table
  uv run python benchmarks/pii.py --verbose  # also print examples of mistakes
"""
import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

from logsleuth.redactor import Redactor, find_spans

LOGS = Path(__file__).resolve().parents[2] / "demo" / "logs"
MIN_RECALL = 0.99  # the quality gate: below this, CI fails


def main() -> int:
    parser = argparse.ArgumentParser(description="PII redaction benchmark")
    parser.add_argument("--verbose", action="store_true", help="print example mistakes")
    args = parser.parse_args()

    truth = [json.loads(line) for line in (LOGS / "pii_truth.jsonl").open()]
    by_file = defaultdict(list)
    for t in truth:
        by_file[t["file"]].append(t)

    # A fixed, non-secret key: this is test data, and a fixed key makes
    # results identical between runs, so changes can be compared.
    r = Redactor(b"benchmark-key-not-a-secret")
    total, leaked, wrong = Counter(), Counter(), Counter()
    false_pos = 0

    for fname, items in by_file.items():
        labels, redacted_lines = {}, []
        # Line by line, exactly like production ingest redacts each record.
        for line in (LOGS / fname).read_text().splitlines():
            for s, e, kind in find_spans(line):
                labels[line[s:e]] = kind
            redacted_lines.append(r.redact(line))
        redacted = "\n".join(redacted_lines)

        truth_values = {t["value"] for t in items}
        extras = [(v, k) for v, k in labels.items() if v not in truth_values]
        false_pos += len(extras)
        if args.verbose:
            for v, k in extras[:8]:
                print(f"  extra in {fname}: {k:<12} {v!r}")

        for t in items:
            total[t["type"]] += 1
            if t["value"] in redacted:
                leaked[t["type"]] += 1  # the value survived redaction: a leak
            elif labels.get(t["value"]) != t["type"]:
                # Caught, but under another label or only partly matched.
                wrong[t["type"]] += 1
                if args.verbose and wrong[t["type"]] <= 3:
                    print(f"  wrong label: expected {t['type']}, got "
                          f"{labels.get(t['value'], 'partial match')} for {t['value']!r}")

    print(f"{'type':<12}{'total':>7}{'leaked':>8}{'recall':>9}{'wrong label':>13}")
    for k in sorted(total):
        rec = 1 - leaked[k] / total[k]
        print(f"{k:<12}{total[k]:>7}{leaked[k]:>8}{rec:>9.2%}{wrong[k]:>13}")

    overall = 1 - sum(leaked.values()) / sum(total.values())
    print(f"\nOverall recall: {overall:.2%}   Extra redactions (false positives): {false_pos}")
    if overall < MIN_RECALL:
        print(f"FAIL: recall below {MIN_RECALL:.0%}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
