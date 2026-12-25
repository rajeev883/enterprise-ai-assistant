"""Saved answers, so that an identical request doesn't pay a provider twice.

Exact match only: the key is a hash of everything that shapes the answer. An answer is
saved if repeating it is what the caller would expect:
  - its alias is in cached_aliases in models.yaml
  - the temperature is 0. A higher one, or none, asks for variety
  - no tools are involved. A tool call is a step in a live task, not an answer
  - it is complete, and the alias's first choice wrote it. A backup's answer would
    otherwise outlive the outage that caused it
"""

import hashlib
import json
import logging
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Any, Literal

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.providers.base import CompletionRequest, CompletionResult, Usage
from app.routing import Route

logger = logging.getLogger("gateway")

DEFAULT_TTL_SECONDS = 3600
# Redis is small and also holds the rate limits and the agents' queue.
MAX_ANSWER_CHARS = 20_000

# What the x-gateway-cache header says.
CacheStatus = Literal["hit", "miss", "off"]


@dataclass(frozen=True, slots=True)
class CachedAnswer:
    text: str
    model: str
    usage: Usage  # of the original request
    cost_usd: Decimal  # what the original cost, so what a hit saves
    saved_at: float

    @property
    def age_seconds(self) -> int:
        return max(0, int(time.time() - self.saved_at))


@dataclass(frozen=True, slots=True)
class CacheControl:
    """The caller's Cache-Control header, with the meaning it has in HTTP."""

    read: bool = True
    write: bool = True

    @classmethod
    def parse(cls, header: str) -> "CacheControl":
        directives = {part.strip().lower() for part in header.split(",")}
        no_store = "no-store" in directives
        return cls(read=not no_store and "no-cache" not in directives, write=not no_store)


class ResponseCache:
    """If Redis is down, every request is a miss."""

    def __init__(self, redis: Redis, aliases: frozenset[str], ttl_seconds: int) -> None:
        self._redis = redis
        self._aliases = aliases
        self._ttl_seconds = ttl_seconds

    def key(
        self, team_id: int, alias: str, first_choice: Route, request: CompletionRequest
    ) -> str | None:
        """Where the answer to this request is kept, or None if it must not be."""
        if self._ttl_seconds <= 0 or alias not in self._aliases or request.temperature != 0:
            return None
        if request.tools or any(m.tool_calls or m.role == "tool" for m in request.messages):
            return None
        parts = {
            # Teams don't share answers. A fast reply would tell one what another asked.
            "team": team_id,
            "alias": alias,
            # A change of model in models.yaml then starts afresh.
            "target": first_choice.target.model_dump(),
            "provider": first_choice.provider.name,
            "request": asdict(request),
        }
        digest = hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()
        return f"answer:{digest}"

    async def get(self, key: str) -> CachedAnswer | None:
        try:
            saved = await self._redis.get(key)
        except RedisError as exc:
            _log_redis_down(exc)
            return None
        if saved is None:
            return None
        try:
            return _load(json.loads(saved))
        except (ValueError, KeyError, TypeError, ArithmeticError):
            # Written by another version of the gateway. It is replaced by the new answer.
            logger.warning("a saved answer can't be read")
            return None

    async def save(
        self, key: str, route: Route, result: CompletionResult, cost_usd: Decimal
    ) -> None:
        if route.is_fallback or result.finish_reason != "stop" or result.tool_calls:
            return
        if not result.text.strip() or len(result.text) > MAX_ANSWER_CHARS:
            return
        value = {
            "text": result.text,
            "model": route.target.model,
            "usage": asdict(result.usage),
            "cost_usd": str(cost_usd),
            "saved_at": time.time(),
        }
        try:
            await self._redis.set(key, json.dumps(value), ex=self._ttl_seconds)
        except RedisError as exc:
            _log_redis_down(exc)


def ttl_from(settings: Mapping[str, str]) -> int:
    """How long answers are kept, in seconds. 0 turns the cache off."""
    value = (settings.get("CACHE_TTL_SECONDS") or "").strip()
    return int(value) if value else DEFAULT_TTL_SECONDS


def _load(saved: dict[str, Any]) -> CachedAnswer:
    return CachedAnswer(
        text=saved["text"],
        model=saved["model"],
        usage=Usage(**saved["usage"]),
        cost_usd=Decimal(saved["cost_usd"]),
        saved_at=float(saved["saved_at"]),
    )


def _log_redis_down(exc: RedisError) -> None:
    logger.warning("answers not cached, Redis error: %s", type(exc).__name__)
