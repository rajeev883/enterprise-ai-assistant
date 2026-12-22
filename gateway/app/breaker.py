"""Circuit breaker, one circuit per provider, kept in Redis.

closed     calls go through; consecutive failures are counted
open       calls are skipped until the cool-down ends
half-open  one probe call is let through; its result closes or reopens the circuit

The state is in Redis so every gateway instance shares it. Each step is a Lua
script, which Redis runs atomically, so two instances can't both send the probe.
"""

import logging
from collections.abc import Awaitable
from typing import cast

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.config import RoutingConfig

logger = logging.getLogger("gateway")

# Redis's own clock is used, so gateway machines with skewed clocks still agree.
_NOW_MS = """
local time = redis.call('TIME')
local now = time[1] * 1000 + math.floor(time[2] / 1000)
"""

# KEYS: circuit, probe. ARGV: how long a probe may take before another is allowed.
_ALLOW = (
    _NOW_MS
    + """
local open_until = tonumber(redis.call('HGET', KEYS[1], 'open_until'))
if not open_until then return 1 end
if now < open_until then return 0 end
if redis.call('SET', KEYS[2], '1', 'NX', 'PX', ARGV[1]) then return 1 end
return 0
"""
)

_STATE = (
    _NOW_MS
    + """
local open_until = tonumber(redis.call('HGET', KEYS[1], 'open_until'))
if not open_until then return 0 end
if now < open_until then return 2 end
return 1
"""
)

# KEYS: circuit, probe. ARGV: failure threshold, cool-down. Returns 1 if now open.
_RECORD_FAILURE = (
    _NOW_MS
    + """
local open_until = tonumber(redis.call('HGET', KEYS[1], 'open_until'))
if open_until and now < open_until then return 1 end
local failures = redis.call('HINCRBY', KEYS[1], 'failures', 1)
if open_until or failures >= tonumber(ARGV[1]) then
  redis.call('HSET', KEYS[1], 'open_until', string.format('%.0f', now + tonumber(ARGV[2])))
  redis.call('DEL', KEYS[2])
  return 1
end
return 0
"""
)


class CircuitBreaker:
    """If Redis is down, every circuit counts as closed.

    The breaker is an optimisation. Losing it should not take the gateway down.
    """

    def __init__(self, redis: Redis, config: RoutingConfig) -> None:
        self._redis = redis
        self._threshold = config.breaker_failure_threshold
        self._cooldown_ms = int(config.breaker_cooldown_seconds * 1000)

    async def allow(self, provider: str) -> bool:
        return await self._run(_ALLOW, provider, self._cooldown_ms, default=1) == 1

    async def record_failure(self, provider: str) -> bool:
        """Count a failure. Returns True if the circuit is now open."""
        is_open = (
            await self._run(
                _RECORD_FAILURE, provider, self._threshold, self._cooldown_ms, default=0
            )
            == 1
        )
        if is_open:
            logger.warning("circuit open: provider=%s", provider)
        return is_open

    async def record_success(self, provider: str) -> None:
        try:
            await self._redis.delete(*_keys(provider))
        except RedisError as exc:
            _log_redis_down(exc)

    async def state(self, provider: str) -> int:
        """0 closed, 1 half-open, 2 open."""
        return await self._run(_STATE, provider, default=0)

    async def _run(self, script: str, provider: str, *args: int, default: int) -> int:
        try:
            result = self._redis.eval(script, 2, *_keys(provider), *map(str, args))
            return int(await cast(Awaitable[int], result))
        except RedisError as exc:
            _log_redis_down(exc)
            return default


def _keys(provider: str) -> tuple[str, str]:
    # The braces keep both keys on one node if Redis is ever run as a cluster.
    return f"breaker:{{{provider}}}", f"breaker:{{{provider}}}:probe"


def _log_redis_down(exc: RedisError) -> None:
    logger.warning("circuit breaker unavailable, Redis error: %s", type(exc).__name__)
