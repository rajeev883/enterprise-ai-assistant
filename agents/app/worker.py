"""The Celery worker: takes runs from Redis and works on them in the background."""

import asyncio
import os
from typing import Any
from uuid import UUID

from celery import Celery
from celery.signals import (
    setup_logging,
    worker_process_init,
    worker_process_shutdown,
    worker_ready,
)

from app import telemetry, tracing
from app.config import Settings
from app.services import advance, open_store

settings = Settings.from_env(os.environ)

METRICS_PORT = 9100

celery = Celery("agents", broker=settings.redis_url)
celery.conf.update(
    task_ignore_result=True,  # results are in Postgres
    # A task leaves the queue when it is done, not when it starts. If the worker dies,
    # another one gets it and carries on from the run's last checkpoint.
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
    # The API publishes. If Redis is down it should say so at once.
    broker_transport_options={"socket_connect_timeout": 2, "max_retries": 1},
)


@celery.task(name="agents.advance", bind=True, max_retries=3)  # type: ignore[untyped-decorator]
def advance_run(self: Any, run_id: str) -> None:
    try:
        status = asyncio.run(advance(UUID(run_id), settings))
    except Exception:  # a bug, which isn't tried again
        telemetry.RUNS.labels("failed").inc()
        raise
    if status == "failed":
        if self.request.retries < self.max_retries:
            telemetry.RETRIES.inc()
        else:
            telemetry.RUNS.labels("failed").inc()
        # Usually a provider's quota. The checkpoint keeps the work done so far.
        raise self.retry(countdown=60 * 2**self.request.retries)


@setup_logging.connect  # type: ignore[untyped-decorator]
def write_json_logs(**_: Any) -> None:
    """Connecting to this signal keeps Celery from setting up logs of its own."""
    tracing.start_logs(settings.log_level)


# Runs happen in forked processes, and the thread that sends spans doesn't survive a fork.
@worker_process_init.connect  # type: ignore[untyped-decorator]
def start_tracing(**_: Any) -> None:
    tracing.start("agents-worker", os.environ)


@worker_process_shutdown.connect  # type: ignore[untyped-decorator]
def stop_tracing(**_: Any) -> None:
    tracing.stop()


@worker_ready.connect  # type: ignore[untyped-decorator]
def serve_metrics(**_: Any) -> None:
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        telemetry.serve_worker_metrics(METRICS_PORT)


@worker_ready.connect  # type: ignore[untyped-decorator]
def pick_up_unfinished(**_: Any) -> None:
    """Queue runs again that Redis lost, or that were decided while it was down."""

    async def unfinished() -> list[UUID]:
        async with open_store(settings) as (_, store):
            return await store.unfinished()

    for run_id in asyncio.run(unfinished()):
        advance_run.delay(str(run_id))
