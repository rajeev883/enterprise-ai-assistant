"""How much people may ask in a day. Guests have no account, so each one is known only by
the network address, and all of them together have a limit too. People who are signed in are
counted by their account, so that nobody can use up the month's budget for everyone.

The counters are in Redis, so they survive a restart of the UI. Redis never gets the
address itself, only a keyed hash of it, and forgets that after a day.
"""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import cast

import streamlit as st
from redis import Redis
from redis.exceptions import RedisError

from app import login
from app.network import network, visitor
from app.services import Problem

redis = Redis.from_url(
    os.environ.get("REDIS_URL") or "redis://localhost:6379/2",
    socket_connect_timeout=2,
    socket_timeout=2,
)

_DAY = 24 * 60 * 60
_ALL = "guests:all"
# For each network address. The document service has a limit for all guests together, but it
# can't tell that two visits are the same person.
_GUEST_PDFS = 3

# KEYS: this person's counter, and everyone's if there is one. ARGV: their limits, then the
# seconds to keep them. Counts one question on all or on none. Returns which one is full (0
# for none), and the seconds until it starts again.
_SPEND = """
for i, key in ipairs(KEYS) do
  if tonumber(redis.call('GET', key) or 0) >= tonumber(ARGV[i]) then
    return {i, redis.call('TTL', key)}
  end
end
for _, key in ipairs(KEYS) do
  if redis.call('INCR', key) == 1 then redis.call('EXPIRE', key, ARGV[#ARGV]) end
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
    """Around everything that asks a model. A question that fails is free."""
    spend()
    try:
        yield
    except Problem:
        give_back()
        raise


def spend() -> None:
    """Count one question, or raise a Problem if there is none left."""
    settings = login.settings
    if login.is_guest():
        limits = {_own_key(): settings.guest_questions, _ALL: settings.guest_questions_total}
        _spend_as_guest(limits, "guest questions")
    elif settings.on and settings.person_questions:
        try:
            full, seconds = _spend({_person_key(): settings.person_questions})
        except RedisError:
            return  # they were invited, and the gateway's budget still holds
        if full:
            raise Problem(
                "You have used your questions for today",
                f"There are {settings.person_questions} a day for each person, and new ones "
                f"{_when(seconds)}.",
            )


def upload() -> None:
    """Count a guest's PDF. Without this, a reload would give a guest new uploads, and one
    visitor could use up those of all guests."""
    if login.is_guest():
        _spend_as_guest({_own_key("pdfs"): _GUEST_PDFS}, "PDF uploads")


def _spend_as_guest(limits: dict[str, int], what: str) -> None:
    """Without Redis nobody can count, so guests have to wait."""
    try:
        full, seconds = _spend(limits)
    except RedisError as exc:
        raise Problem(
            "The guest demo isn't available right now",
            "Please try again later.",
            detail=str(exc),
        ) from exc
    if full == 1:
        raise Problem(
            f"You have used your {what} for today", f"There are new ones {_when(seconds)}."
        )
    if full == 2:
        raise Problem(
            f"All {what} for today are used up",
            f"Guests share a small free allowance. There are new ones {_when(seconds)}.",
        )


def _spend(limits: dict[str, int]) -> tuple[int, int]:
    values = map(str, limits.values())
    result = redis.eval(_SPEND, len(limits), *limits, *values, str(_DAY))
    full, seconds = cast(list[int], result)
    return full, seconds


def give_back() -> None:
    settings = login.settings
    if login.is_guest():
        keys = [_own_key(), _ALL]
    elif settings.on and settings.person_questions:
        keys = [_person_key()]
    else:
        return
    try:
        redis.eval(_GIVE_BACK, len(keys), *keys)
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


def _own_key(what: str = "one") -> str:
    address = visitor(st.context.headers.get("X-Forwarded-For"))
    address = address or network(st.context.ip_address or "")
    return f"guests:{what}:{login.derive(login.settings.secret, f'guest {address}')}"


def _person_key() -> str:
    return f"people:{login.derive(login.settings.secret, f'person {login.user_id()}')}"


def _when(seconds: int) -> str:
    if seconds < 5400:
        return f"in {max(1, round(seconds / 60))} minutes"
    return f"in about {round(seconds / 3600)} hours"
