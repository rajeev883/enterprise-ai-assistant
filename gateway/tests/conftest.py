import os
from collections.abc import AsyncIterator, Callable, Iterator

import httpx
import pytest
import pytest_asyncio
from fakeredis import FakeAsyncRedis
from harness import Gateway, running_gateway
from redis.asyncio import Redis

from app.providers.base import CompletionRequest, Message


@pytest.fixture
def request_() -> CompletionRequest:
    return CompletionRequest(
        messages=[Message("system", "Be brief."), Message("user", "Hi")],
        max_tokens=50,
        temperature=0.2,
        stop=["END"],
    )


@pytest.fixture
def client_for() -> Callable[..., httpx.AsyncClient]:
    """An HTTP client that answers every call from a handler, without a network."""

    def build(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    return build


@pytest_asyncio.fixture
async def redis() -> AsyncIterator[Redis]:
    """An in-memory stand-in, or the empty test server named by TEST_REDIS_URL.

    CI sets TEST_REDIS_URL so the Lua scripts also run on a real Redis.
    """
    url = os.environ.get("TEST_REDIS_URL")
    client = Redis.from_url(url) if url else FakeAsyncRedis()
    for key in await client.keys("*"):
        await client.delete(key)
    yield client
    await client.aclose()


@pytest.fixture(scope="session")
def gateway() -> Iterator[Gateway]:
    """One gateway shared by all end-to-end tests. Each test makes its own teams."""
    with running_gateway() as running:
        yield running
