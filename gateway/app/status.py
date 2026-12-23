"""Traffic over a recent period, for the UI's status page.

Like /metrics it needs no key, so it names no team and must not be public.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Annotated

import asyncpg
from fastapi import HTTPException, Query, Request

from app.db import Pool

Days = Annotated[int, Query(ge=1, le=90)]

# Parameters: $1 is the number of days, $2 the unit of a bar, $3 the reader's time zone.
# The steps take the time zone too, because a day isn't always 24 hours.
_FIRST = (
    "date_add(date_subtract(date_trunc($2, now(), $3), $1 * interval '1 day', $3), "
    "('1 ' || $2)::interval, $3)"
)
_FAILED = "status IN ('error', 'interrupted')"


@dataclass(frozen=True, slots=True)
class Provider:
    provider: str
    requests: int
    median_ms: int | None
    cost_usd: Decimal


@dataclass(frozen=True, slots=True)
class Bar:
    start: datetime
    ok: int
    failed: int


@dataclass(frozen=True, slots=True)
class Traffic:
    unit: str
    ok: int
    failed: int
    cancelled: int  # the caller left before the end
    from_backup: int
    median_ms: int | None  # of the successful ones, as is p95
    p95_ms: int | None
    cost_usd: Decimal
    providers: list[Provider]
    bars: list[Bar]


async def show(
    request: Request, days: Days = 1, timezone: Annotated[str, Query(max_length=64)] = "UTC"
) -> Traffic:
    """One day is the last 24 hours, by hour. More are shown by day in the given time zone."""
    pool: Pool = request.app.state.pool
    unit = "hour" if days == 1 else "day"
    try:
        # One snapshot, so that the parts add up to the totals.
        async with (
            pool.acquire() as connection,
            connection.transaction(isolation="repeatable_read", readonly=True),
        ):
            totals = await connection.fetchrow(
                f"""
                SELECT count(*) FILTER (WHERE status = 'ok') AS ok,
                       count(*) FILTER (WHERE {_FAILED}) AS failed,
                       count(*) FILTER (WHERE status = 'cancelled') AS cancelled,
                       count(*) FILTER (WHERE status = 'ok' AND fallback_used) AS from_backup,
                       {_percentile(0.5)} AS median_ms,
                       {_percentile(0.95)} AS p95_ms,
                       coalesce(sum(cost_usd), 0) AS cost_usd
                FROM usage_logs WHERE ts >= {_FIRST}
                """,
                days,
                unit,
                timezone,
            )
            providers = await connection.fetch(
                f"""
                SELECT provider, count(*) AS requests, {_percentile(0.5)} AS median_ms,
                       sum(cost_usd) AS cost_usd
                FROM usage_logs WHERE ts >= {_FIRST} AND status = 'ok'
                GROUP BY provider ORDER BY requests DESC, provider
                """,
                days,
                unit,
                timezone,
            )
            bars = await connection.fetch(
                f"""
                SELECT start, count(*) FILTER (WHERE status = 'ok') AS ok,
                       count(*) FILTER (WHERE {_FAILED}) AS failed
                FROM generate_series({_FIRST}, now(), ('1 ' || $2)::interval, $3) AS start
                LEFT JOIN usage_logs ON ts >= {_FIRST} AND date_trunc($2, ts, $3) = start
                GROUP BY start ORDER BY start
                """,
                days,
                unit,
                timezone,
            )
    except asyncpg.InvalidParameterValueError:
        raise HTTPException(400, "Unknown time zone") from None
    assert totals is not None
    return Traffic(
        unit=unit,
        **totals,
        providers=[Provider(**row) for row in providers],
        bars=[Bar(**row) for row in bars],
    )


def _percentile(share: float) -> str:
    return (
        f"(percentile_cont({share}) WITHIN GROUP (ORDER BY latency_ms) "
        "FILTER (WHERE status = 'ok'))::int"
    )
