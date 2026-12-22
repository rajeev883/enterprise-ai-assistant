"""The Celery worker: takes runs from Redis and works on them in the background."""

import asyncio
import logging
import os
from typing import Any
from uuid import UUID

from celery import Celery
from celery.signals import worker_ready

from app.config import Settings
from app.services import advance, open_store

settings = Settings.from_env(os.environ)
logging.getLogger("httpx").setLevel(logging.WARNING)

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
    status = asyncio.run(advance(UUID(run_id), settings))
    if status == "failed":
        # Usually a provider's quota. The checkpoint keeps the work done so far.
        raise self.retry(countdown=60 * 2**self.request.retries)


@worker_ready.connect  # type: ignore[untyped-decorator]
def pick_up_unfinished(**_: Any) -> None:
    """Queue runs again that Redis lost, or that were decided while it was down."""

    async def unfinished() -> list[UUID]:
        async with open_store(settings) as (_, store):
            return await store.unfinished()

    for run_id in asyncio.run(unfinished()):
        advance_run.delay(str(run_id))
