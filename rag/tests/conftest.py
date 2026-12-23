"""Fakes that stand in for the models and the gateway, and a real Postgres if one is given."""

import json
import math
import os
import re
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from pathlib import Path

import asyncpg
import chromadb
import httpx
import pytest

from app.config import Settings
from app.main import Overrides, create_app
from app.store import tokenize


class FakeEmbedder:
    """Counts words into a small vector, so texts that share words are close."""

    SIZE = 256

    def embed_passages(self, texts: Sequence[str]) -> list[Sequence[float]]:
        return [self.embed_query(text) for text in texts]

    def embed_query(self, text: str) -> Sequence[float]:
        vector = [0.0] * self.SIZE
        for word in tokenize(text):
            vector[sum(word.encode()) % self.SIZE] += 1.0
        length = math.sqrt(sum(value * value for value in vector)) or 1.0
        return [value / length for value in vector]

    def count_tokens(self, text: str) -> int:
        return len(re.findall(r"\w+|[^\w\s]", text))


class FakeReranker:
    """Scores by the share of the question's words that the passage contains."""

    def score(self, question: str, passages: Sequence[str]) -> list[float]:
        words = set(tokenize(question))
        return [len(words & set(tokenize(text))) / (len(words) or 1) for text in passages]


def sse(text: str, finish_reason: str | None = "stop", **chunk: object) -> str:
    """The text as the gateway streams it, one word at a time."""
    deltas = [({"content": word}, None) for word in re.findall(r"\S+\s*", text)]
    if finish_reason:
        deltas.append(({}, finish_reason))
    chunks = [chunk | {"choices": [{"delta": d, "finish_reason": reason}]} for d, reason in deltas]
    chunks.append(chunk | {"choices": [], "usage": {"cost_usd": "0.002"}})
    return "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"


class FakeGateway(httpx.AsyncBaseTransport):
    """Answers as the gateway would. A test sets `reply` to choose what the model says."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.traces: list[str] = []
        self.reply: Callable[[dict], str | httpx.Response] = lambda body: "1: SUPPORTED"

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(await request.aread())
        self.requests.append(body)
        self.traces.append(request.headers.get("traceparent", ""))
        reply = self.reply(body)
        if isinstance(reply, httpx.Response):
            return reply
        model = f"{body['model']}-model"
        headers = {"x-gateway-provider": "fake"}
        if body["stream"]:
            return httpx.Response(200, headers=headers, text=sse(reply, model=model))
        # The checker is a backup and costs half as much as the writer.
        is_writer = body["model"] == "smart"
        headers |= {
            "x-gateway-fallback": "false" if is_writer else "true",
            "x-gateway-cost-usd": "0.002" if is_writer else "0.001",
        }
        choice = {"message": {"role": "assistant", "content": reply}, "finish_reason": "stop"}
        return httpx.Response(200, headers=headers, json={"model": model, "choices": [choice]})


@pytest.fixture
def gateway() -> FakeGateway:
    return FakeGateway()


@pytest.fixture
async def database_url() -> AsyncIterator[str]:
    """A temporary database, dropped afterwards."""
    server = os.environ.get("TEST_DATABASE_URL")
    if not server:
        pytest.skip("set TEST_DATABASE_URL to run the end-to-end tests")
    name = f"test_{uuid.uuid4().hex}"
    admin = await asyncpg.connect(server)
    await admin.execute(f"CREATE DATABASE {name}")
    try:
        yield f"{server.rsplit('/', 1)[0]}/{name}"
    finally:
        await admin.execute(f"DROP DATABASE {name} WITH (FORCE)")
        await admin.close()


@pytest.fixture
async def client(
    database_url: str, gateway: FakeGateway, tmp_path: Path
) -> AsyncIterator[httpx.AsyncClient]:
    settings = Settings(
        database_url=database_url,
        index_dir=tmp_path / "index",
        gateway_api_key="gw_test",
        # Chroma's in-memory clients share data, so each test needs its own name.
        embedding_model=f"fake-{uuid.uuid4().hex}",
    )
    overrides = Overrides(FakeEmbedder(), FakeReranker(), chromadb.EphemeralClient(), gateway)
    app = create_app(settings, overrides)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://rag"
        ) as http_client,
    ):
        yield http_client
