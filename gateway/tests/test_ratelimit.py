import asyncio

import pytest
from redis.asyncio import Redis

from app.ratelimit import RateLimited, RateLimiter

BIG = 1_000_000


@pytest.fixture
def limiter(redis):
    return RateLimiter(redis)


async def refused(limiter, **kwargs):
    with pytest.raises(RateLimited) as caught:
        await limiter.take(1, **kwargs)
    return caught.value.retry_after_seconds


async def test_requests_over_the_limit_are_refused_with_the_wait(limiter):
    for _ in range(2):
        await limiter.take(1, rpm=2, tpm=BIG, estimated_tokens=1)
    # Two per minute refill one every 30 seconds.
    assert await refused(limiter, rpm=2, tpm=BIG, estimated_tokens=1) in (29, 30)


async def test_the_bucket_refills_over_time(limiter):
    # 120 per minute refills one every 0.5 s, much slower than this loop runs.
    with pytest.raises(RateLimited):
        for _ in range(130):
            await limiter.take(1, rpm=120, tpm=BIG, estimated_tokens=0)
    await asyncio.sleep(0.55)
    await limiter.take(1, rpm=120, tpm=BIG, estimated_tokens=0)


async def test_simultaneous_requests_cannot_overdraw(limiter):
    results = await asyncio.gather(
        *(limiter.take(1, rpm=5, tpm=BIG, estimated_tokens=1) for _ in range(20)),
        return_exceptions=True,
    )
    assert results.count(None) == 5


async def test_teams_do_not_share_a_bucket(limiter):
    await limiter.take(1, rpm=1, tpm=BIG, estimated_tokens=1)
    await limiter.take(2, rpm=1, tpm=BIG, estimated_tokens=1)


async def test_a_refusal_for_tokens_does_not_use_up_a_request(limiter):
    await limiter.take(1, rpm=2, tpm=100, estimated_tokens=100)
    await refused(limiter, rpm=2, tpm=100, estimated_tokens=50)
    await limiter.take(1, rpm=2, tpm=100, estimated_tokens=0)


async def test_tokens_used_beyond_the_estimate_are_charged(limiter):
    await limiter.take(1, rpm=BIG, tpm=100, estimated_tokens=10)
    await limiter.settle(1, tpm=100, estimated_tokens=10, used_tokens=160)
    # The bucket is at -60, and needs 70 more tokens at 100 per minute.
    assert await refused(limiter, rpm=BIG, tpm=100, estimated_tokens=10) in (41, 42)


async def test_unused_estimate_is_given_back(limiter):
    await limiter.take(1, rpm=BIG, tpm=100, estimated_tokens=100)
    await limiter.settle(1, tpm=100, estimated_tokens=100, used_tokens=0)
    await limiter.take(1, rpm=BIG, tpm=100, estimated_tokens=99)


async def test_a_request_bigger_than_the_bucket_is_allowed_when_it_is_full(limiter):
    await limiter.take(1, rpm=BIG, tpm=100, estimated_tokens=250)
    assert await refused(limiter, rpm=BIG, tpm=100, estimated_tokens=1) > 60


async def test_requests_go_through_when_redis_is_down():
    nowhere = Redis.from_url("redis://127.0.0.1:1", socket_connect_timeout=0.2)
    await RateLimiter(nowhere).take(1, rpm=1, tpm=1, estimated_tokens=1)
    await nowhere.aclose()
