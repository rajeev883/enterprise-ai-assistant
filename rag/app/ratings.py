"""Thumbs up or down for an answer. Nothing says who gave it."""

import asyncio
import logging
from datetime import datetime
from typing import Annotated
from uuid import UUID

import asyncpg
from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, StringConstraints

from app.db import Pool

logger = logging.getLogger("rag")

router = APIRouter(prefix="/ratings", tags=["ratings"])

_KEEP = "interval '90 days'"
_LATEST = 20


_STORABLE = r"^[^\x00]*$"  # Postgres can't store a zero byte


class RatingIn(BaseModel):
    helpful: bool
    question: Annotated[str, StringConstraints(max_length=2000, pattern=_STORABLE)] | None = None
    answer: Annotated[str, StringConstraints(max_length=20_000, pattern=_STORABLE)] | None = None


class RatingOut(RatingIn):
    ts: datetime


class RatingsOut(BaseModel):
    helpful: int
    unhelpful: int
    latest_unhelpful: list[RatingOut]


@router.put("/{answer_id}", status_code=204)
async def rate(answer_id: UUID, rating: RatingIn, request: Request) -> None:
    """Rating the same answer again replaces the first rating."""
    pool: Pool = request.app.state.pool
    await pool.execute(
        "INSERT INTO ratings (answer_id, helpful, question, answer) VALUES ($1, $2, $3, $4) "
        "ON CONFLICT (answer_id) DO UPDATE SET helpful = excluded.helpful, ts = now()",
        answer_id,
        rating.helpful,
        rating.question,
        rating.answer,
    )


@router.delete("/{answer_id}", status_code=204)
async def withdraw(answer_id: UUID, request: Request) -> None:
    await request.app.state.pool.execute("DELETE FROM ratings WHERE answer_id = $1", answer_id)


@router.get("")
async def summary(request: Request, days: Annotated[int, Query(ge=1, le=90)] = 7) -> RatingsOut:
    pool: Pool = request.app.state.pool
    counts = await pool.fetchrow(
        "SELECT count(*) FILTER (WHERE helpful) AS helpful, "
        "count(*) FILTER (WHERE NOT helpful) AS unhelpful "
        "FROM ratings WHERE ts >= now() - $1 * interval '1 day'",
        days,
    )
    latest = await pool.fetch(
        "SELECT ts, helpful, question, answer FROM ratings "
        "WHERE NOT helpful AND ts >= now() - $1 * interval '1 day' ORDER BY ts DESC LIMIT $2",
        days,
        _LATEST,
    )
    assert counts is not None
    return RatingsOut(**counts, latest_unhelpful=[RatingOut(**row) for row in latest])


async def forget_old(pool: Pool) -> None:
    await pool.execute(f"DELETE FROM ratings WHERE ts < now() - {_KEEP}")


async def keep_forgetting(pool: Pool) -> None:
    """The privacy page promises the 90 days, so this can't wait for the next rating."""
    while True:
        try:
            await forget_old(pool)
        except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError) as exc:
            logger.error("old ratings not deleted: %s: %s", type(exc).__name__, exc)
        await asyncio.sleep(3600)
