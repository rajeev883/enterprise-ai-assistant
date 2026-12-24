"""The agent service's HTTP API: start runs, follow them, and decide on approvals."""

import asyncio
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

import psycopg
import psycopg_pool
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, StringConstraints

from app import approvals, tracing
from app.auth import User
from app.config import Settings
from app.memory import Note, Notes
from app.services import actions, open_notes, open_store
from app.store import Row, TooManyRuns
from app.tools.base import ToolError

logger = logging.getLogger("agents")

Enqueue = Callable[[UUID], Awaitable[None]]


class NewRun(BaseModel):
    message: Annotated[
        str,
        # Postgres can't store a zero byte.
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=8000, pattern=r"^[^\x00]*$"
        ),
    ]


class RunStarted(BaseModel):
    id: UUID
    status: str


class StepOut(BaseModel):
    id: int
    agent: str
    type: str
    payload: dict[str, Any]
    tokens: int
    created_at: datetime


class ApprovalOut(BaseModel):
    id: UUID
    run_id: UUID
    action: str
    args: dict[str, Any]
    reason: str
    request: str
    created_at: datetime


class RunOut(BaseModel):
    id: UUID
    status: str
    input: str
    output: dict[str, Any] | None
    error: str | None
    tokens: int
    cost_usd: Decimal
    created_at: datetime
    updated_at: datetime
    steps: list[StepOut]


class RunSummary(BaseModel):
    id: UUID
    status: str
    input: str
    created_at: datetime


class DecisionIn(BaseModel):
    decision: approvals.Decision
    args: dict[str, Any] | None = None  # for "edit": the fields to change
    note: Annotated[str, StringConstraints(max_length=1000)] = ""


class MemoryOut(BaseModel):
    preferences: dict[str, str]
    notes: list[Note]


async def _enqueue(run_id: UUID) -> None:
    from app.worker import advance_run

    # Publishing blocks on the network, so it mustn't hold up the event loop.
    await asyncio.to_thread(advance_run.delay, str(run_id))


def create_app(
    settings: Settings | None = None, enqueue: Enqueue = _enqueue, notes: Notes | None = None
) -> FastAPI:
    config = settings or Settings.from_env(os.environ)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        tracing.start_logs(config.log_level)
        tracing.start("agents", os.environ)
        async with open_store(config) as (_, store):
            app.state.store = store
            app.state.enqueue = enqueue
            app.state.auth_secret = config.auth_secret
            app.state.shares = (config.tasks_per_day, config.tasks_at_once)
            app.state.actions = {tool.name: tool for tool in actions(store, config)}
            app.state.open_notes = lambda: notes or open_notes(config)
            yield
        tracing.stop()

    app = FastAPI(title="Agent service", lifespan=lifespan)
    app.add_api_route("/health", health, methods=["GET"])
    app.add_api_route("/metrics", metrics, methods=["GET"], include_in_schema=False)
    app.add_api_route("/runs", start_run, methods=["POST"], status_code=202)
    app.add_api_route("/runs", recent_runs, methods=["GET"])
    app.add_api_route("/runs/{run_id}", get_run, methods=["GET"])
    app.add_api_route("/approvals", pending_approvals, methods=["GET"])
    app.add_api_route("/approvals/{approval_id}", decide, methods=["POST"])
    app.add_api_route("/memory", get_memory, methods=["GET"])
    app.add_api_route(
        "/memory/preferences/{key}", forget_preference, methods=["DELETE"], status_code=204
    )
    app.add_api_route("/memory/notes/{note_id}", forget_note, methods=["DELETE"], status_code=204)
    for error in (psycopg.OperationalError, psycopg_pool.PoolTimeout):
        app.add_exception_handler(error, _on_database_down)
    tracing.trace_requests(app)
    return app


async def health() -> dict[str, str]:
    return {"status": "ok"}


async def metrics() -> Response:
    """How long people take to decide. The worker serves the metrics of the runs."""
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


async def start_run(body: NewRun, request: Request, user: User) -> RunStarted:
    state = request.app.state
    trace_parent = tracing.headers().get("traceparent")
    if state.auth_secret:
        try:
            run_id = await state.store.create_run_within(
                user, body.message, trace_parent, *state.shares
            )
        except TooManyRuns as exc:
            raise HTTPException(429, str(exc)) from exc
    else:
        run_id = await state.store.create_run(user, body.message, trace_parent)
    await _queue(request, run_id)
    return RunStarted(id=run_id, status="queued")


async def recent_runs(
    request: Request, user: User, limit: Annotated[int, Query(ge=1, le=100)] = 20
) -> list[RunSummary]:
    """The user's latest runs, newest first."""
    rows = await request.app.state.store.recent_runs(user, limit)
    return [RunSummary(**row) for row in rows]


async def get_run(run_id: UUID, request: Request, user: User) -> RunOut:
    store = request.app.state.store
    run = await store.run(run_id)
    if run is None or run["user_id"] != user:
        raise HTTPException(404, "No such run")
    steps = [
        StepOut(type=step["step_type"], payload=step["payload_json"], **_pick(step, StepOut))
        for step in await store.steps(run_id)
    ]
    return RunOut(steps=steps, **_pick(run, RunOut))


async def pending_approvals(request: Request, user: User) -> list[ApprovalOut]:
    rows = await request.app.state.store.pending_approvals(user)
    return [
        ApprovalOut(args=row["args_json"], request=row["input"], **_pick(row, ApprovalOut))
        for row in rows
    ]


async def decide(approval_id: UUID, body: DecisionIn, request: Request, user: User) -> RunStarted:
    state = request.app.state
    try:
        run_id = await approvals.decide(
            state.store, state.actions, approval_id, user, body.decision, body.args, body.note
        )
    except approvals.NotFound as exc:
        raise HTTPException(404, "No such approval") from exc
    except approvals.AlreadyDecided as exc:
        raise HTTPException(409, "This was already decided") from exc
    except ToolError as exc:
        raise HTTPException(400, str(exc)) from exc
    await _queue(request, run_id)
    return RunStarted(id=run_id, status="queued")


async def get_memory(request: Request, user: User) -> MemoryOut:
    state = request.app.state
    notes = await asyncio.to_thread(state.open_notes)
    return MemoryOut(preferences=await state.store.preferences(user), notes=await notes.all(user))


async def forget_preference(key: str, request: Request, user: User) -> None:
    if not await request.app.state.store.delete_preference(user, key):
        raise HTTPException(404, "No such preference")


async def forget_note(note_id: str, request: Request, user: User) -> None:
    notes = await asyncio.to_thread(request.app.state.open_notes)
    if not await notes.delete(user, note_id):
        raise HTTPException(404, "No such note")


async def _queue(request: Request, run_id: UUID) -> None:
    try:
        await request.app.state.enqueue(run_id)
    except Exception as exc:  # the broker's errors depend on its transport
        logger.error("can't queue run %s: %s", run_id, exc)
        await request.app.state.store.set_status(run_id, "failed", error="The queue is unavailable")
        raise HTTPException(503, "The queue is unavailable") from exc


async def _on_database_down(_: Request, exc: Exception) -> JSONResponse:
    logger.error("database error: %s", exc)
    return JSONResponse({"detail": "The database is unavailable"}, status_code=503)


def _pick(row: Row, model: type[BaseModel]) -> Row:
    """The columns that go into the response under their own name."""
    return {key: row[key] for key in model.model_fields if key in row}


app = create_app()
