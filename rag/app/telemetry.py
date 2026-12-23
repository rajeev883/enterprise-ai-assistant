"""Prometheus metrics, served at /metrics, and a span for each stage of an answer."""

import time
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager

from opentelemetry import context, trace
from prometheus_client import Counter, Gauge, Histogram

from app.tracing import tracer

STAGES = ("retrieve", "embed", "dense", "bm25", "rerank", "generate", "verify")
_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120)

STAGE_SECONDS = Histogram(
    "rag_stage_seconds",
    "Time spent in each stage of answering a question. 'retrieve' contains the four of the search",
    ["stage"],
    buckets=_BUCKETS,
)
ANSWER_SECONDS = Histogram(
    "rag_answer_seconds", "Time from a question to its checked answer", buckets=_BUCKETS
)
FAILURES = Counter("rag_failures", "Questions that got an error, by what failed", ["cause"])
PASSAGES = Gauge("rag_passages", "Passages in the search index")
ANSWERS = Counter("rag_answers", "Answers, by confidence", ["confidence"])
CLAIMS = Counter("rag_claims", "Sentences checked against their sources", ["verdict"])

# Prometheus misses the first count of a series that it has never seen at zero.
for _stage in STAGES:
    STAGE_SECONDS.labels(_stage)
for _confidence in ("high", "low", "none"):
    ANSWERS.labels(_confidence)
for _verdict in ("supported", "unsupported"):
    CLAIMS.labels(_verdict)
for _cause in ("gateway", "limit", "storage"):
    FAILURES.labels(_cause)


@contextmanager
def stage(name: str) -> Iterator[None]:
    started = time.perf_counter()
    try:
        with tracer.start_as_current_span(name):
            yield
    finally:
        STAGE_SECONDS.labels(name).observe(time.perf_counter() - started)


async def stage_of_stream(name: str, items: AsyncIterator[str]) -> AsyncIterator[str]:
    """`stage` for a stream. Its span is the current one only while the next item is
    made. An unfinished generator is closed from another task, where OpenTelemetry
    couldn't restore the previous span."""
    started = time.perf_counter()
    span = tracer.start_span(name)
    inside = trace.set_span_in_context(span)
    try:
        while True:
            token = context.attach(inside)
            try:
                item = await anext(items)
            except StopAsyncIteration:
                return
            finally:
                context.detach(token)
            yield item
    except Exception as exc:
        span.set_status(trace.StatusCode.ERROR, str(exc))
        raise
    finally:
        span.end()
        STAGE_SECONDS.labels(name).observe(time.perf_counter() - started)


def describe_answer(confidence: str, passages: int, removed: int) -> None:
    """Put the outcome on the request's span."""
    trace.get_current_span().set_attributes(
        {"rag.confidence": confidence, "rag.passages": passages, "rag.removed_sentences": removed}
    )
