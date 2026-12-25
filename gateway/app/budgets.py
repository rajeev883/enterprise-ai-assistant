"""Monthly budgets, cost accounting and the usage log."""

import json
import logging
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

import asyncpg

from app.auth import Caller
from app.cache import CachedAnswer
from app.db import Pool
from app.providers.base import CompletionRequest, Usage
from app.routing import Route

logger = logging.getLogger("gateway")

Status = Literal["ok", "error", "interrupted", "cancelled"]

# Stands in the place of the provider when a saved answer was given.
CACHE = "cache"

# Months follow UTC, whatever time zone the database server uses.
MONTH_START = "date_trunc('month', now(), 'UTC')"


class BudgetExceeded(Exception):
    def __init__(self, spent: Decimal, budget: Decimal) -> None:
        super().__init__(
            f"This team's monthly budget is used up: ${spent:.4f} spent of ${budget:.2f}. "
            "It resets on the 1st (UTC)."
        )


async def check_budget(pool: Pool, caller: Caller) -> None:
    """Requests already running aren't counted yet, so spend can end slightly over."""
    spent: Decimal = await pool.fetchval(
        f"SELECT coalesce(sum(cost_usd), 0) FROM usage_logs "
        f"WHERE team_id = $1 AND ts >= {MONTH_START}",
        caller.team_id,
    )
    if spent >= caller.monthly_budget_usd:
        raise BudgetExceeded(spent, caller.monthly_budget_usd)


def estimate_tokens(text_length: int) -> int:
    """About four characters per token in English. Only used until, or in place
    of, a real count from the provider."""
    return -(-text_length // 4)


def estimate_input_tokens(request: CompletionRequest) -> int:
    text = sum(
        len(m.content) + sum(len(c.name) + len(c.arguments) for c in m.tool_calls)
        for m in request.messages
    )
    tools = sum(
        len(t.name) + len(t.description) + len(json.dumps(t.parameters)) for t in request.tools
    )
    return estimate_tokens(text + tools)


@dataclass(slots=True)
class UsageRecord:
    """What one request used. Filled in as the request runs, then saved once."""

    caller: Caller
    alias: str
    estimated_input_tokens: int
    started: float = field(default_factory=time.monotonic)
    route: Route | None = None
    cached: CachedAnswer | None = None  # set instead of the route
    usage: Usage | None = None
    output_chars: int = 0
    first_token_at: float | None = None
    status: Status = "error"
    cost_usd: Decimal = Decimal(0)

    @property
    def provider(self) -> str | None:
        if self.cached:
            return CACHE
        return self.route.provider.name if self.route else None

    @property
    def model(self) -> str | None:
        if self.cached:
            return self.cached.model
        return self.route.target.model if self.route else None

    def billable_usage(self) -> Usage:
        """The provider's count or, if the answer was cut short, an estimate.

        A saved answer used no tokens and costs nothing.

        The provider bills for an answer that was cut short. Counting it as zero
        would let a caller avoid its budget by disconnecting early.
        """
        if self.route is None:
            return Usage()
        if self.usage is not None and self.usage != Usage():
            return self.usage
        return Usage(self.estimated_input_tokens, estimate_tokens(self.output_chars))

    async def save(self, pool: Pool) -> None:
        usage = self.billable_usage()
        now = time.monotonic()
        try:
            self.cost_usd = await pool.fetchval(
                """
                INSERT INTO usage_logs (
                    team_id, key_id, alias, provider, model, input_tokens, output_tokens,
                    cost_usd, latency_ms, ttft_ms, status, fallback_used)
                VALUES ($1, $2, $3, $4, $5, $6, $7,
                    coalesce(
                        (SELECT ($6::int * input_per_1k_usd + $7::int * output_per_1k_usd) / 1000
                         FROM model_prices WHERE provider = $4 AND model = $5), 0),
                    $8, $9, $10, $11)
                RETURNING cost_usd
                """,
                self.caller.team_id,
                self.caller.key_id,
                self.alias,
                self.provider,
                self.model,
                usage.input_tokens,
                usage.output_tokens,
                _ms(self.started, now),
                _ms(self.started, self.first_token_at) if self.first_token_at else None,
                self.status,
                self.route.is_fallback if self.route else False,
            )
        except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError):
            # The caller has its answer already. Don't turn it into an error.
            logger.exception("usage not saved: team=%s %s", self.caller.team_id, usage)


def _ms(start: float, end: float) -> int:
    return round((end - start) * 1000)


@dataclass(frozen=True, slots=True)
class TeamUsage:
    team_id: int
    team: str
    monthly_budget_usd: Decimal
    cost_usd: Decimal
    requests: int
    failed_requests: int
    fallbacks: int
    input_tokens: int
    output_tokens: int


async def usage_this_month(pool: Pool) -> list[TeamUsage]:
    rows = await pool.fetch(
        f"""
        SELECT t.id AS team_id, t.name AS team, t.monthly_budget_usd,
               coalesce(sum(u.cost_usd), 0) AS cost_usd,
               count(u.id) AS requests,
               count(u.id) FILTER (WHERE u.status <> 'ok') AS failed_requests,
               count(u.id) FILTER (WHERE u.fallback_used) AS fallbacks,
               coalesce(sum(u.input_tokens), 0) AS input_tokens,
               coalesce(sum(u.output_tokens), 0) AS output_tokens
        FROM teams t
        LEFT JOIN usage_logs u ON u.team_id = t.id AND u.ts >= {MONTH_START}
        GROUP BY t.id ORDER BY t.id
        """
    )
    return [TeamUsage(**row) for row in rows]


@dataclass(frozen=True, slots=True)
class TeamSpend:
    team: str
    monthly_budget_usd: Decimal
    this_month_usd: Decimal
    today_usd: Decimal


async def spend_by_team(pool: Pool) -> list[TeamSpend]:
    rows = await pool.fetch(
        f"""
        SELECT t.name AS team, t.monthly_budget_usd,
               coalesce(sum(u.cost_usd), 0) AS this_month_usd,
               coalesce(sum(u.cost_usd) FILTER (
                   WHERE u.ts >= date_trunc('day', now(), 'UTC')), 0) AS today_usd
        FROM teams t
        LEFT JOIN usage_logs u ON u.team_id = t.id AND u.ts >= {MONTH_START}
        GROUP BY t.id
        """
    )
    return [TeamSpend(**row) for row in rows]
