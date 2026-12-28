"""Ingest speed benchmark.

Generates a fixed synthetic Docker + Pino file (demo/generate_logs.py --format pino),
runs the real `logsleuth ingest` command on it with a fresh database,
and reports lines per second.

Fast but wrong doesn't count, so it also fails if lines are missing or if planted
sensitive values (from a sample of requests) reached the database.

Exits with code 1 on a failed check, or when ingest takes longer than --max-seconds.

Usage:
  uv run --with faker==40.83.0 python benchmarks/ingest.py                  # 600k lines
  uv run --with faker==40.83.0 python benchmarks/ingest.py --lines 50000 --max-seconds 20
  uv run --with faker==40.83.0 python benchmarks/ingest.py --lines 50000 --profile
"""
import argparse
import cProfile
import hashlib
import json
import os
import platform
import pstats
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from logsleuth import cli, store

GENERATOR = Path(__file__).resolve().parents[2] / "demo" / "generate_logs.py"
SAMPLE = 2000  # planted values checked for leaks, spread evenly over the file


def check_sample(con, truth_path: Path) -> tuple[int, int, list[str]]:
    """Look for planted values in the database. Returns (values whose request was
    found, values sampled, types that leaked).

    Only types are reported: a benchmark that prints leaks would be a leak itself.
    """
    truth = [json.loads(line) for line in truth_path.open()]
    sample = truth[::max(1, len(truth) // SAMPLE)]
    con.execute("CREATE TEMP TABLE planted (request_id VARCHAR, kind VARCHAR, value VARCHAR)")
    con.executemany("INSERT INTO planted VALUES (?, ?, ?)",
                    [(t["request_id"], t["type"], t["value"]) for t in sample])
    # Join on the request ID, so each value is only looked for in its own lines.
    found, leaks = con.execute(
        "SELECT count(DISTINCT p.value), "
        "list(DISTINCT p.kind) FILTER (contains(l.raw, p.value) OR contains(l.message, p.value)) "
        "FROM planted p JOIN logs l USING (request_id)").fetchone()
    return found, len({t["value"] for t in sample}), sorted(leaks or [])


def main() -> int:
    p = argparse.ArgumentParser(description="Ingest speed benchmark")
    p.add_argument("--lines", type=int, default=600_000)
    p.add_argument("--max-seconds", type=float, help="time budget: exit 1 if ingest is slower")
    p.add_argument("--profile", action="store_true",
                   help="also list the 10 slowest functions (the profiler slows ingest down)")
    p.add_argument("--workers", type=int, default=1)
    args = p.parse_args()

    with tempfile.TemporaryDirectory(prefix="logsleuth-bench-") as tmp:
        folder = Path(tmp)
        subprocess.run([sys.executable, str(GENERATOR), "--format", "pino",
                        "--lines", str(args.lines), "--out", tmp], check=True)
        log = folder / "pino.log"
        with log.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()[:12]

        # A fixed, non-secret key and a throwaway database, never the ones in .env.
        os.environ["LOGSLEUTH_HMAC_KEY"] = "benchmark-key-not-a-secret"
        os.environ["LOGSLEUTH_DB"] = str(folder / "bench.duckdb")

        wall, cpu = time.perf_counter(), time.process_time()
        if args.profile:
            profiler = cProfile.Profile()
            profiler.runcall(cli.ingest, [log], args.workers)
        else:
            cli.ingest([log], args.workers)
        wall, cpu = time.perf_counter() - wall, time.process_time() - cpu

        con = store.connect()
        stored = con.execute("SELECT count(*) FROM logs").fetchone()[0]
        checked, sampled, leaks = check_sample(con, folder / "pii_truth.jsonl")
        con.close()

        print(f"\nInput     {args.lines:,} lines, {log.stat().st_size / 1e6:.0f} MB, sha256 {digest}")
        print(f"Machine   {platform.system()} {platform.machine()}, {os.cpu_count()} cores, "
              f"Python {platform.python_version()}")
        print(f"Ingest    {wall:.1f} s wall, {cpu:.1f} s CPU in the main process, "
              f"{args.workers} worker(s)")
        print(f"Speed     {args.lines / wall:,.0f} lines/s")
        print(f"Checks    {stored:,} lines stored, {checked:,} planted values checked, "
              f"leaked types: {', '.join(leaks) or 'none'}")

    if args.profile:
        print("\nTop 10 by own time (profiled, so don't compare the speed above with other runs):")
        pstats.Stats(profiler).strip_dirs().sort_stats("tottime").print_stats(10)

    failures = []
    if stored != args.lines:
        failures.append(f"stored {stored:,} of {args.lines:,} lines")
    if checked != sampled:  # can't check what isn't there, so don't pass
        failures.append(f"requests of {sampled - checked:,} sampled values not found")
    if leaks:
        failures.append(f"planted values leaked: {', '.join(leaks)}")
    if args.max_seconds and wall > args.max_seconds:
        failures.append(f"over the time budget of {args.max_seconds:g} s")
    for failure in failures:
        print(f"FAIL: {failure}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
