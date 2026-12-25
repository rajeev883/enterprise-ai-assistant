"""Saved answers: the rules with a Redis, then end to end with a real Postgres."""

import json
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal

import httpx
import openai
import pytest
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisDown
from test_metrics import scrape
from test_teams import COST, logged

from app.cache import MAX_ANSWER_CHARS, CacheControl, ResponseCache, ttl_from
from app.config import Target
from app.providers.base import CompletionRequest, CompletionResult, Message, Tool, ToolCall, Usage
from app.providers.openai import OpenAIProvider
from app.routing import Route

REQUEST = CompletionRequest(messages=[Message("user", "Hi")], max_tokens=50, temperature=0)
RESULT = CompletionResult("Hello", "stop", Usage(3, 2))


@pytest.fixture
def route(client_for: Callable[..., httpx.AsyncClient]) -> Route:
    client = client_for(lambda _: httpx.Response(500))
    return Route(OpenAIProvider("fake", client, "http://fake"), Target(provider="fake", model="m"))


@pytest.fixture
def cache(redis: Redis) -> ResponseCache:
    return ResponseCache(redis, frozenset({"smart", "cheap"}), 60)


# --- what may be saved, and under which key ---


def test_the_same_request_has_the_same_key(cache, route):
    again = replace(REQUEST, messages=[Message("user", "Hi")])
    assert cache.key(1, "smart", route, REQUEST) == cache.key(1, "smart", route, again)


def test_everything_that_shapes_the_answer_changes_the_key(cache, route):
    other_model = replace(route, target=Target(provider="fake", model="m2"))
    other_options = replace(
        route, target=Target(provider="fake", model="m", extra_body={"effort": "low"})
    )
    keys = [
        cache.key(1, "smart", route, REQUEST),
        cache.key(2, "smart", route, REQUEST),
        cache.key(1, "cheap", route, REQUEST),
        cache.key(1, "smart", other_model, REQUEST),
        cache.key(1, "smart", other_options, REQUEST),
        cache.key(1, "smart", route, replace(REQUEST, messages=[Message("user", "hi")])),
        cache.key(1, "smart", route, replace(REQUEST, messages=[Message("system", "Hi")])),
        cache.key(1, "smart", route, replace(REQUEST, max_tokens=51)),
        cache.key(1, "smart", route, replace(REQUEST, top_p=0.5)),
        cache.key(1, "smart", route, replace(REQUEST, stop=["END"])),
    ]
    assert None not in keys
    assert len(set(keys)) == len(keys)


@pytest.mark.parametrize(
    "changes",
    [
        {"temperature": None},
        {"temperature": 0.7},
        {"tools": [Tool("add", "", {})]},
        {"messages": [Message("assistant", "", (ToolCall("1", "add", "{}"),))]},
        {"messages": [Message("tool", "3", tool_call_id="1")]},
    ],
)
def test_varied_answers_and_tool_use_are_not_cached(cache, route, changes):
    assert cache.key(1, "smart", route, replace(REQUEST, **changes)) is None


def test_other_aliases_and_a_ttl_of_zero_are_not_cached(cache, redis, route):
    assert cache.key(1, "private-smart", route, REQUEST) is None
    off = ResponseCache(redis, frozenset({"smart"}), 0)
    assert off.key(1, "smart", route, REQUEST) is None


async def test_an_answer_comes_back_whole_and_expires(cache, redis, route):
    await cache.save("answer:x", route, RESULT, Decimal("0.007"))
    found = await cache.get("answer:x")
    assert (found.text, found.model, found.usage) == ("Hello", "m", Usage(3, 2))
    assert found.cost_usd == Decimal("0.007")
    assert 0 < await redis.ttl("answer:x") <= 60


@pytest.mark.parametrize(
    "result",
    [
        replace(RESULT, finish_reason="length"),
        replace(RESULT, finish_reason="content_filter"),
        replace(RESULT, text=" "),
        replace(RESULT, text="x" * (MAX_ANSWER_CHARS + 1)),
        replace(RESULT, tool_calls=(ToolCall("1", "add", "{}"),)),
    ],
)
async def test_only_whole_answers_are_saved(cache, route, result):
    await cache.save("answer:x", route, result, Decimal(0))
    assert await cache.get("answer:x") is None


async def test_a_backups_answer_is_not_saved(cache, route):
    await cache.save("answer:x", replace(route, is_fallback=True), RESULT, Decimal(0))
    assert await cache.get("answer:x") is None


@pytest.mark.parametrize("saved", ["not json", "{}", "[]", json.dumps({"text": "Hello"})])
async def test_an_unreadable_entry_is_a_miss(cache, redis, saved):
    await redis.set("answer:x", saved)
    assert await cache.get("answer:x") is None


async def test_without_redis_every_request_is_a_miss(cache, redis, route, monkeypatch):
    async def down(*args, **kwargs):
        raise RedisDown

    monkeypatch.setattr(redis, "get", down)
    monkeypatch.setattr(redis, "set", down)
    await cache.save("answer:x", route, RESULT, Decimal(0))
    assert await cache.get("answer:x") is None


@pytest.mark.parametrize(
    ("header", "read", "write"),
    [
        ("", True, True),
        ("max-age=0", True, True),
        ("no-cache", False, True),
        ("No-Store", False, False),
        ("no-cache, no-store", False, False),
    ],
)
def test_cache_control(header, read, write):
    assert CacheControl.parse(header) == CacheControl(read, write)


def test_ttl_setting():
    assert ttl_from({}) == ttl_from({"CACHE_TTL_SECONDS": ""}) == 3600
    assert ttl_from({"CACHE_TTL_SECONDS": "0"}) == 0


# --- end to end ---


def post(gateway, key, model="ok", cache_control=None, **body):
    headers = {"authorization": f"Bearer {key}"}
    if cache_control:
        headers["cache-control"] = cache_control
    messages = [{"role": "user", "content": "Hi"}]
    return httpx.post(
        f"{gateway.url}/v1/chat/completions",
        headers=headers,
        json={"model": model, "messages": messages, "temperature": 0} | body,
        timeout=10,
    )


def test_a_repeated_request_is_free_and_skips_the_provider(gateway):
    team_id, key = gateway.new_team()
    before, calls = scrape(gateway), gateway.provider.calls
    first, second = post(gateway, key), post(gateway, key)
    after = scrape(gateway)

    assert gateway.provider.calls == calls + 1
    assert [r.headers["x-gateway-cache"] for r in (first, second)] == ["miss", "hit"]
    assert [Decimal(r.headers["x-gateway-cost-usd"]) for r in (first, second)] == [COST, 0]
    assert second.headers["x-gateway-provider"] == "cache"
    assert int(second.headers["age"]) >= 0
    one, two = first.json(), second.json()
    assert one.pop("id") != two.pop("id")
    del one["created"], two["created"]
    assert one == two

    rows = logged(gateway, team_id, count=2)
    assert [(r["provider"], r["model"], r["cost_usd"]) for r in rows] == [
        ("fake", "ok", COST),
        ("cache", "ok", 0),
    ]
    assert (rows[1]["input_tokens"], rows[1]["output_tokens"], rows[1]["status"]) == (0, 0, "ok")

    def added(name):
        return after[name] - before.get(name, 0)

    assert added('gateway_cache_lookups_total{result="hit"}') == 1
    assert added('gateway_cache_lookups_total{result="miss"}') == 1
    assert added("gateway_cache_saved_usd_total") == pytest.approx(float(COST))


def test_streams_and_whole_answers_share_what_is_saved(gateway):
    _, key = gateway.new_team()
    sdk = gateway.sdk(key)
    calls = gateway.provider.calls

    def stream():
        chunks = list(
            sdk.chat.completions.create(
                model="ok",
                messages=[{"role": "user", "content": "Hi"}],
                temperature=0,
                stream=True,
                stream_options={"include_usage": True},
            )
        )
        text = "".join(c.choices[0].delta.content or "" for c in chunks if c.choices)
        finish = [c.choices[0].finish_reason for c in chunks if c.choices][-1]
        return text, finish, chunks[-1].usage

    text, finish, usage = stream()
    assert (text, finish, Decimal(usage.cost_usd)) == ("Hello there", "stop", COST)
    text, finish, usage = stream()
    assert (text, finish, Decimal(usage.cost_usd)) == ("Hello there", "stop", 0)
    assert usage.total_tokens == 5
    whole = post(gateway, key)
    assert whole.headers["x-gateway-cache"] == "hit"
    assert whole.json()["choices"][0]["message"]["content"] == "Hello there"
    assert gateway.provider.calls == calls + 1


def test_a_stream_that_breaks_is_not_saved(gateway):
    _, key = gateway.new_team()
    for _ in range(2):
        response = post(gateway, key, "breaks", stream=True)
        assert response.headers["x-gateway-cache"] == "miss"
        assert "stream_interrupted" in response.text


def test_callers_can_opt_out(gateway):
    _, key = gateway.new_team()

    def ask(cache_control=None):
        return post(gateway, key, cache_control=cache_control).headers["x-gateway-cache"]

    assert ask("no-store") == "off"
    assert ask() == "miss"  # so the one before wasn't saved
    assert ask("no-cache") == "miss"
    assert ask() == "hit"


def test_teams_do_not_share_answers(gateway):
    keys = [gateway.new_team()[1] for _ in range(2)]
    assert [post(gateway, key).headers["x-gateway-cache"] for key in keys] == ["miss", "miss"]


def test_a_backups_answer_is_asked_for_again(gateway):
    _, key = gateway.new_team()
    answers = [post(gateway, key, "down-then-ok") for _ in range(2)]
    assert [a.headers["x-gateway-cache"] for a in answers] == ["miss", "miss"]


def test_a_hit_counts_as_a_request_but_gives_its_tokens_back(gateway):
    # Each request is estimated at 500 of the 600 tokens a minute. Five can pass only
    # because their tokens are given back.
    long = [{"role": "user", "content": "x" * 2000}]
    _, key = gateway.new_team(rpm=5, tpm=600)
    answers = [post(gateway, key, messages=long) for _ in range(6)]
    assert [a.status_code for a in answers] == [200] * 5 + [429]
    assert [a.headers["x-gateway-cache"] for a in answers[:5]] == ["miss"] + ["hit"] * 4


def test_a_team_without_budget_gets_no_saved_answers_either(gateway):
    team_id, key = gateway.new_team(budget="0.01")
    for cache_control in (None, "no-store"):  # $0.014
        post(gateway, key, cache_control=cache_control).raise_for_status()
    assert post(gateway, key).status_code == 402
    gateway.admin("PATCH", f"/teams/{team_id}", json={"monthly_budget_usd": "1"})
    assert post(gateway, key).headers["x-gateway-cache"] == "hit"


def test_sdk_callers_can_opt_out_with_a_header(gateway):
    _, key = gateway.new_team()
    sdk: openai.OpenAI = gateway.sdk(key)
    calls = gateway.provider.calls
    for _ in range(2):
        sdk.chat.completions.create(
            model="ok",
            messages=[{"role": "user", "content": "Hi"}],
            temperature=0,
            extra_headers={"cache-control": "no-store"},
        )
    assert gateway.provider.calls == calls + 2
