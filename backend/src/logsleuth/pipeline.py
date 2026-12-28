"""Parse and redact lines, optionally in several worker processes.

Python runs one thread of Python code at a time, so using more cores needs
processes. Only parsing and redaction move to them, the slow parts of ingest.
Reading files and writing to DuckDB stay in the main process.
"""
from __future__ import annotations

import multiprocessing
from collections import Counter, deque
from collections.abc import Iterable, Iterator
from concurrent.futures import ProcessPoolExecutor
from itertools import batched
from typing import Self

from logsleuth.parser import LogRecord, parse_line
from logsleuth.redactor import Redactor

CHUNK = 1000  # lines per task: big enough that sending them costs little

_worker_redactor: Redactor  # one per worker process, set when it starts


def _start_worker(redactor: Redactor) -> None:
    global _worker_redactor
    _worker_redactor = redactor


def _process_chunk(lines: tuple[str, ...], source: str) -> tuple[list[LogRecord], Counter[str]]:
    _worker_redactor.counts = Counter()
    records = [_worker_redactor.redact_record(parse_line(line, source)) for line in lines]
    return records, _worker_redactor.counts


class Pipeline:
    """Turns raw lines into redacted records, in order. Use it as a context manager."""

    def __init__(self, redactor: Redactor, workers: int = 1):
        self._redactor = redactor
        self._pool = None
        # Chunks in flight. Reading waits for the slowest worker, so memory stays flat.
        self._window = workers * 2
        if workers > 1:
            # "spawn" starts clean processes. Forking (Linux's default) would copy a
            # process in which DuckDB already runs threads, which can deadlock.
            self._pool = ProcessPoolExecutor(
                workers, multiprocessing.get_context("spawn"), _start_worker, (redactor,))

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc) -> None:
        if self._pool:
            self._pool.shutdown(cancel_futures=True)

    def run(self, lines: Iterable[str], source: str) -> Iterator[LogRecord]:
        if not self._pool:
            for line in lines:
                yield self._redactor.redact_record(parse_line(line, source))
            return
        pending = deque()
        for chunk in batched(lines, CHUNK):
            pending.append(self._pool.submit(_process_chunk, chunk, source))
            if len(pending) >= self._window:
                yield from self._finish(pending.popleft())
        while pending:
            yield from self._finish(pending.popleft())

    def _finish(self, task) -> list[LogRecord]:
        records, counts = task.result()  # an error in a worker is raised here
        self._redactor.counts.update(counts)
        return records
