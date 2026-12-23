"""Prometheus metrics of the agents.

The runs happen in the worker, so most of these are served by the worker and not by the
API. Celery forks a process per run slot. PROMETHEUS_MULTIPROC_DIR, set in Docker
Compose, makes those processes share their numbers through files.
"""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from prometheus_client import (
    CollectorRegistry,
    Counter,
    Histogram,
    multiprocess,
    start_http_server,
)

from app.gateway import Reply
from app.store import RunFigures
from app.tracing import tracer

RUNS = Counter("agents_runs", "Runs that ended, by how they ended", ["status"])
RETRIES = Counter("agents_run_retries", "Times that a failed run was queued to try again")
RUN_SECONDS = Histogram(
    "agents_run_seconds",
    "Time from a request to its result, without the time spent waiting for a person",
    buckets=(1, 2.5, 5, 10, 20, 30, 45, 60, 90, 120, 180, 300, 600, 1200),
)
RUN_STEPS = Histogram(
    "agents_run_steps",
    "Steps in a run's audit trail",
    buckets=(2, 4, 6, 8, 10, 12, 15, 20, 25, 30, 40, 60),
)
STEP_SECONDS = Histogram(
    "agents_step_seconds",
    "Time of one model or tool call",
    ["agent", "type"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 30, 60, 120, 300),
)
TOKENS = Counter("agents_tokens", "LLM tokens", ["agent"])
COST = Counter("agents_cost_usd", "Cost of the agents' own model calls in USD")
APPROVALS_REQUESTED = Counter(
    "agents_approvals_requested", "Times that a run stopped to ask a person", ["action"]
)
APPROVAL_WAIT = Histogram(
    "agents_approval_wait_seconds",
    "Time from asking a person to their decision",
    ["decision"],
    buckets=(5, 15, 30, 60, 120, 300, 600, 1800, 3600, 14400, 86400),
)

# Prometheus misses the first count of a series that it has never seen at zero.
for _status in ("completed", "rejected", "stopped", "failed"):
    RUNS.labels(_status)
for _agent in ("supervisor", "researcher", "writer", "reviewer", "actor", "memory"):
    STEP_SECONDS.labels(_agent, "model")
    TOKENS.labels(_agent)
for _action in ("send_email", "create_ticket", "update_record", "use_draft", "ask_human"):
    APPROVALS_REQUESTED.labels(_action)
for _decision in ("approved", "edited", "rejected"):
    APPROVAL_WAIT.labels(_decision)


@contextmanager
def step(agent: str, type_: str, name: str) -> Iterator[None]:
    """Time one model or tool call, as a metric and as a span."""
    started = time.perf_counter()
    try:
        with tracer.start_as_current_span(name, attributes={"agent": agent}):
            yield
    finally:
        STEP_SECONDS.labels(agent, type_).observe(time.perf_counter() - started)


def model_replied(agent: str, reply: Reply) -> None:
    TOKENS.labels(agent).inc(reply.tokens)
    COST.inc(float(reply.cost_usd))


def run_ended(status: str, figures: RunFigures) -> None:
    RUNS.labels(status).inc()
    RUN_SECONDS.observe(figures.seconds)
    RUN_STEPS.observe(figures.steps)


def decided(decision: str, asked_at: datetime) -> None:
    APPROVAL_WAIT.labels(decision).observe((datetime.now(UTC) - asked_at).total_seconds())


def serve_worker_metrics(port: int) -> None:
    registry = CollectorRegistry(support_collectors_without_names=True)
    multiprocess.MultiProcessCollector(registry)  # type: ignore[no-untyped-call]
    start_http_server(port, registry=registry)
