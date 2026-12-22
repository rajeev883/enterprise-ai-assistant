from collections.abc import Callable

import httpx
import pytest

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
