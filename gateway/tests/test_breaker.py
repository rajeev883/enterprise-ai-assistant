import asyncio

import pytest
from redis.asyncio import Redis

from app.breaker import CircuitBreaker
from app.config import RoutingConfig

COOLDOWN = 0.1


@pytest.fixture
def breaker(redis):
    config = RoutingConfig(breaker_failure_threshold=3, breaker_cooldown_seconds=COOLDOWN)
    return CircuitBreaker(redis, config)


async def open_circuit(breaker, provider="p"):
    return [await breaker.record_failure(provider) for _ in range(3)]


async def test_opens_after_the_threshold(breaker):
    assert await breaker.allow("p")
    assert await open_circuit(breaker) == [False, False, True]
    assert not await breaker.allow("p")


async def test_circuits_are_separate_per_provider(breaker):
    await open_circuit(breaker)
    assert await breaker.allow("other")


async def test_a_success_resets_the_count(breaker):
    await breaker.record_failure("p")
    await breaker.record_failure("p")
    await breaker.record_success("p")
    assert await open_circuit(breaker) == [False, False, True]


async def test_only_one_probe_is_allowed_after_the_cooldown(breaker):
    await open_circuit(breaker)
    await asyncio.sleep(COOLDOWN + 0.02)
    allowed = await asyncio.gather(*(breaker.allow("p") for _ in range(20)))
    assert allowed.count(True) == 1


async def test_a_failed_probe_reopens_the_circuit_at_once(breaker):
    await open_circuit(breaker)
    await asyncio.sleep(COOLDOWN + 0.02)
    assert await breaker.allow("p")
    assert await breaker.record_failure("p")
    assert not await breaker.allow("p")


async def test_a_successful_probe_closes_the_circuit(breaker):
    await open_circuit(breaker)
    await asyncio.sleep(COOLDOWN + 0.02)
    assert await breaker.allow("p")
    await breaker.record_success("p")
    assert all([await breaker.allow("p") for _ in range(3)])


async def test_state_follows_the_circuit(breaker):
    assert await breaker.state("p") == 0
    await open_circuit(breaker)
    assert await breaker.state("p") == 2
    await asyncio.sleep(COOLDOWN + 0.02)
    assert await breaker.state("p") == 1


async def test_calls_go_through_when_redis_is_down():
    nowhere = Redis.from_url("redis://127.0.0.1:1", socket_connect_timeout=0.2)
    breaker = CircuitBreaker(nowhere, RoutingConfig(breaker_failure_threshold=1))
    assert not await breaker.record_failure("p")
    await breaker.record_success("p")
    assert await breaker.allow("p")
    await nowhere.aclose()
