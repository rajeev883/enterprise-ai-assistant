"""How much guests may ask. They have no account, so each one is known only by the
network address, and all of them together have a limit too.

The counters are in Redis, so they survive a restart of the UI. Redis never gets the
address itself, only a keyed hash of it, and forgets that after a day.
"""

import ipaddress
import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import cast

import streamlit as st
from redis import Redis
from redis.exceptions import RedisError

from app import login
from app.services import Problem

redis = Redis.from_url(
    os.environ.get("REDIS_URL") or "redis://localhost:6379/2",
    socket_connect_timeout=2,
    socket_timeout=2,
)

_DAY = 24 * 60 * 60
_ALL = "guests:all"

# KEYS: this guest's counter, everyone's counter. ARGV: their limits, seconds to keep them.
# Counts one question on both or on neither. Returns which one is full (0 for none), and
# the seconds until it starts again.
_SPEND = """
for i, key in ipairs(KEYS) do
  if tonumber(redis.call('GET', key) or 0) >= tonumber(ARGV[i]) then
    return {i, redis.call('TTL', key)}
  end
end
for _, key in ipairs(KEYS) do
  if redis.call('INCR', key) == 1 then redis.call('EXPIRE', key, ARGV[3]) end
end
return {0, 0}
"""

# A counter that has expired since must not come back below zero, and without an end.
_GIVE_BACK = """
for _, key in ipairs(KEYS) do
  if tonumber(redis.call('GET', key) or 0) > 0 then redis.call('DECR', key) end
end
"""


@contextmanager
def question() -> Iterator[None]:
    """Around everything that asks a model for a guest. A question that fails is free."""
    spend()
    try:
        yield
    except Problem:
        give_back()
        raise


def spend() -> None:
    """Count one question, or raise a Problem if there is none left. People who are signed
    in aren't counted. Without Redis nobody can count, so guests have to wait."""
    if not login.is_guest():
        return
    limits = (login.settings.guest_questions, login.settings.guest_questions_total)
    try:
        result = redis.eval(_SPEND, 2, _own_key(), _ALL, *map(str, limits), str(_DAY))
    except RedisError as exc:
        raise Problem(
            "The guest demo isn't available right now",
            "Please try again later.",
            detail=str(exc),
        ) from exc
    full, seconds = cast(list[int], result)
    if full == 1:
        raise Problem(
            "You have used your guest questions for today", f"There are new ones {_when(seconds)}."
        )
    if full == 2:
        raise Problem(
            "All guest questions for today are used up",
            f"Guests share a small free allowance. There are new questions {_when(seconds)}.",
        )


def give_back() -> None:
    if login.is_guest():
        try:
            redis.eval(_GIVE_BACK, 2, _own_key(), _ALL)
        except RedisError:
            pass  # the question stays counted


def left() -> int | None:
    """How many questions this guest can still ask, or None if nobody knows."""
    try:
        own, everyone = cast(list[bytes | None], redis.mget(_own_key(), _ALL))
    except RedisError:
        return None
    settings = login.settings
    return max(
        0,
        min(
            settings.guest_questions - int(own or 0),
            settings.guest_questions_total - int(everyone or 0),
        ),
    )


def _own_key() -> str:
    # Caddy writes the visitor's address at the end of this header. Whatever stands before
    # it came from the visitor, who can write anything there.
    forwarded = st.context.headers.get("X-Forwarded-For") or ""
    address = forwarded.rpartition(",")[2].strip() or st.context.ip_address or ""
    return f"guests:one:{login.derive(login.settings.secret, f'guest {_network(address)}')}"


def _network(address: str) -> str:
    """One home or phone gets a whole /64 of IPv6 addresses, and may change within it."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return "unknown"  # all of these share one allowance
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network((ip, 64), strict=False))
    return str(ip)


def _when(seconds: int) -> str:
    if seconds < 5400:
        return f"in {max(1, round(seconds / 60))} minutes"
    return f"in about {round(seconds / 3600)} hours"
