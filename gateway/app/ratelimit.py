"""Token bucket rate limits per team, kept in Redis.

Each team has two buckets: one for requests and one for LLM tokens. A bucket
holds up to one minute's allowance and refills continuously.

A request's token count isn't known until it finishes. So an estimate is taken
up front and settled against the real count afterwards. That can push the token
bucket below zero, in which case the team waits until it has refilled.
"""

import logging
import math
from collections.abc import Awaitable
from typing import cast

from redis.asyncio import Redis
from redis.exceptions import RedisError

logger = logging.getLogger("gateway")

# KEYS: buckets. ARGV: for each bucket, capacity per minute and amount to take.
# Takes from every bucket or from none. Returns 0, or the milliseconds to wait.
_TAKE = """
local time = redis.call('TIME')
local now = time[1] * 1000 + math.floor(time[2] / 1000)
local levels = {}
local wait = 0
for i, key in ipairs(KEYS) do
  local capacity = tonumber(ARGV[2 * i - 1])
  -- A request bigger than the whole bucket is let through when it is full.
  local amount = math.min(tonumber(ARGV[2 * i]), capacity)
  local saved = redis.call('HMGET', key, 'level', 'at')
  local level = tonumber(saved[1]) or capacity
  local elapsed = math.max(0, now - (tonumber(saved[2]) or now))
  level = math.min(capacity, level + elapsed * capacity / 60000)
  levels[i] = level
  if level < amount then
    wait = math.max(wait, math.ceil((amount - level) * 60000 / capacity))
  end
end
if wait > 0 then return wait end
for i, key in ipairs(KEYS) do
  local level = levels[i] - tonumber(ARGV[2 * i])
  redis.call('HSET', key, 'level', string.format('%.4f', level), 'at', string.format('%.0f', now))
  -- A bucket that would be full again can be forgotten.
  local capacity = tonumber(ARGV[2 * i - 1])
  redis.call('PEXPIRE', key, math.ceil((capacity - level) * 60000 / capacity) + 1000)
end
return 0
"""

# KEYS: token bucket. ARGV: tokens used beyond the estimate (negative gives back).
_SETTLE = """
if redis.call('EXISTS', KEYS[1]) == 0 then return 0 end
redis.call('HINCRBYFLOAT', KEYS[1], 'level', -tonumber(ARGV[1]))
local extra = math.max(0, math.ceil(tonumber(ARGV[1]) * 60000 / tonumber(ARGV[2])))
redis.call('PEXPIRE', KEYS[1], redis.call('PTTL', KEYS[1]) + extra)
return 0
"""


class RateLimited(Exception):
    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__(f"Rate limit reached. Try again in {retry_after_seconds} s.")
        self.retry_after_seconds = retry_after_seconds


class RateLimiter:
    """If Redis is down, requests are let through. Budgets, in Postgres, still apply."""

    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def take(self, team_id: int, rpm: int, tpm: int, estimated_tokens: int) -> None:
        """Take one request and the estimated tokens, or raise RateLimited."""
        requests, tokens = _keys(team_id)
        wait_ms = await self._run(_TAKE, [requests, tokens], [rpm, 1, tpm, estimated_tokens])
        if wait_ms > 0:
            raise RateLimited(math.ceil(wait_ms / 1000))

    async def settle(self, team_id: int, tpm: int, estimated_tokens: int, used_tokens: int) -> None:
        """Correct the token bucket once the real count is known."""
        await self._run(_SETTLE, [_keys(team_id)[1]], [used_tokens - estimated_tokens, tpm])

    async def _run(self, script: str, keys: list[str], args: list[int]) -> int:
        try:
            result = self._redis.eval(script, len(keys), *keys, *map(str, args))
            return int(await cast(Awaitable[int], result))
        except RedisError as exc:
            logger.warning("rate limits not applied, Redis error: %s", type(exc).__name__)
            return 0


def _keys(team_id: int) -> tuple[str, str]:
    return f"ratelimit:{{{team_id}}}:requests", f"ratelimit:{{{team_id}}}:tokens"
