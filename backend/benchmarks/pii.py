"""Measure redaction quality against the generator's answer key."""
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

from logsleuth.redactor import Redactor, find_spans

LOGS = Path(__file__).resolve().parents[2] / "demo" / "logs"
MIN_RECALL = 0.99


def main() -> int:
    truth = [json.loads(line) for line in (LOGS / "pii_truth.jsonl").open()]
    by_file = defaultdict(list)
    for t in truth:
        by_file[t["file"]].append(t)

    r = Redactor(b"benchmark-key-not-a-secret")
    total, leaked, wrong = Counter(), Counter(), Counter()
    false_pos = 0

    for fname, items in by_file.items():
        labels, redacted_lines = {}, []
        for line in (LOGS / fname).read_text().splitlines():
            for s, e, kind in find_spans(line):
                labels[line[s:e]] = kind
            redacted_lines.append(r.redact(line))
        redacted = "\n".join(redacted_lines)

        truth_values = {t["value"] for t in items}
        extras = [(v, k) for v, k in labels.items() if v not in truth_values]
        false_pos += len(extras)
        for v, k in extras[:8]:
            print(f"  extra in {fname}: {k:<12} {v!r}")
        for t in items:
            if labels.get(t["value"]) not in (None, t["type"]) or (
                    t["value"] not in labels and t["value"] not in redacted):
                print(f"  wrong label: {t['type']} {t['value']!r}")
                break
                
        for t in items:
            total[t["type"]] += 1
            if t["value"] in redacted:
                leaked[t["type"]] += 1
            elif labels.get(t["value"]) != t["type"]:
                wrong[t["type"]] += 1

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