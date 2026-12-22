"""Prometheus metrics, served at /metrics."""

import time
from collections.abc import Iterator
from contextlib import contextmanager

from prometheus_client import Counter, Histogram

STAGE_SECONDS = Histogram(
    "rag_stage_seconds",
    "Time spent in each stage of answering a question",
    ["stage"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120),
)
ANSWERS = Counter("rag_answers", "Answers, by confidence", ["confidence"])
CLAIMS = Counter("rag_claims", "Sentences checked against their sources", ["verdict"])


@contextmanager
def stage(name: str) -> Iterator[None]:
    started = time.perf_counter()
    try:
        yield
    finally:
        STAGE_SECONDS.labels(name).observe(time.perf_counter() - started)
