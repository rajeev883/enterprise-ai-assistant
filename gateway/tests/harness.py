"""Runs a gateway and a fake provider as real servers, for end-to-end tests."""

import asyncio
import json
import os
import socket
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import asyncpg
import httpx
import openai
import pytest
import uvicorn
from fakeredis import FakeAsyncRedis
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from app.config import GatewayConfig
from app.main import create_app

ADMIN_KEY = "admin-secret"
BEHAVIOURS = ["ok", "down", "bad-key", "rate-limited", "breaks", "endless"]


class FakeProvider:
    """Speaks OpenAI's API. The requested model name picks the behaviour."""

    def __init__(self) -> None:
        self.app = FastAPI()
        self.app.post("/chat/completions")(self.chat)
        self.closed_early = threading.Event()
        self.calls = 0

    async def chat(self, request: Request):
        self.calls += 1
        body = await request.json()
        match body["model"]:
            case "down":
                return JSONResponse({"error": {"message": "boom"}}, status_code=500)
            case "bad-key":
                return JSONResponse({"error": {"message": "no"}}, status_code=401)
            case "rate-limited":
                return JSONResponse(
                    {"error": {"message": "slow down"}}, 429, headers={"retry-after": "7"}
                )
        if body.get("tools") and body["messages"][-1]["role"] == "user":
            return self.tool_call(bool(body.get("stream")))
        if body.get("stream"):
            return StreamingResponse(self.tokens(body["model"]), media_type="text/event-stream")
        return {
            "choices": [{"message": {"content": "Hello there"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2},
        }

    def tool_call(self, stream: bool):
        """Ask for the tool, as OpenAI would: streamed arguments come in pieces."""
        usage = {"prompt_tokens": 3, "completion_tokens": 2}
        call = {"id": "call_1", "type": "function", "function": {"name": "add", "arguments": ""}}
        if not stream:
            call["function"]["arguments"] = '{"a": 1}'
            message = {"role": "assistant", "content": None, "tool_calls": [call]}
            return {
                "choices": [{"message": message, "finish_reason": "tool_calls"}],
                "usage": usage,
            }
        deltas = [
            {"tool_calls": [{"index": 0} | call]},
            {"tool_calls": [{"index": 0, "function": {"arguments": '{"a"'}}]},
            {"tool_calls": [{"index": 0, "function": {"arguments": ": 1}"}}]},
        ]
        choices = [{"index": 0, "delta": d, "finish_reason": None} for d in deltas]
        choices.append({"index": 0, "delta": {}, "finish_reason": "tool_calls"})
        events = [{"choices": [c]} for c in choices] + [{"choices": [], "usage": usage}]
        lines = [f"data: {json.dumps(event)}\n\n" for event in events] + ["data: [DONE]\n\n"]
        return StreamingResponse(iter(lines), media_type="text/event-stream")

    async def tokens(self, model: str):
        def event(delta, finish_reason=None):
            choice = {"index": 0, "delta": delta, "finish_reason": finish_reason}
            return f"data: {json.dumps({'choices': [choice]})}\n\n"

        try:
            yield event({"content": "Hello"})
            if model == "breaks":
                return
            await asyncio.sleep(30 if model == "endless" else 0.5)
        except asyncio.CancelledError:
            self.closed_early.set()
            raise
        yield event({"content": " there"})
        yield event({}, "stop")
        usage = {"prompt_tokens": 3, "completion_tokens": 2}
        yield f"data: {json.dumps({'choices': [], 'usage': usage})}\n\n"
        yield "data: [DONE]\n\n"


@contextmanager
def serve(app: FastAPI) -> Iterator[str]:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        deadline = time.monotonic() + 10
        while not server.started:
            assert thread.is_alive() and time.monotonic() < deadline, "server did not start"
            time.sleep(0.01)
        yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        server.should_exit = True
        thread.join(timeout=10)


@contextmanager
def temporary_database() -> Iterator[str]:
    """Create an empty database on the TEST_DATABASE_URL server, and drop it afterwards."""
    server = os.environ.get("TEST_DATABASE_URL")
    if not server:
        pytest.skip("TEST_DATABASE_URL is not set")
    name = f"gateway_test_{uuid.uuid4().hex[:12]}"

    async def run(sql: str) -> None:
        connection = await asyncpg.connect(server)
        await connection.execute(sql)
        await connection.close()

    asyncio.run(run(f"CREATE DATABASE {name}"))
    try:
        yield f"{server.rsplit('/', 1)[0]}/{name}"
    finally:
        asyncio.run(run(f"DROP DATABASE {name} WITH (FORCE)"))


@dataclass
class Gateway:
    url: str
    provider: FakeProvider
    database_url: str

    def admin(self, method: str, path: str, **kwargs) -> httpx.Response:
        return httpx.request(
            method, f"{self.url}/admin{path}", headers={"X-Admin-Key": ADMIN_KEY}, **kwargs
        )

    def new_team(self, budget="100", rpm=10_000, tpm=10_000_000) -> tuple[int, str]:
        """Create a team with one key. Returns the team's id and the key."""
        team = {
            "name": uuid.uuid4().hex,
            "monthly_budget_usd": budget,
            "rpm_limit": rpm,
            "tpm_limit": tpm,
        }
        team_id = self.admin("POST", "/teams", json=team).raise_for_status().json()["id"]
        key = self.admin("POST", f"/teams/{team_id}/keys").raise_for_status().json()["key"]
        return team_id, key

    def sdk(self, key: str) -> openai.OpenAI:
        return openai.OpenAI(base_url=f"{self.url}/v1", api_key=key, max_retries=0)

    def query(self, sql: str, *args) -> list[asyncpg.Record]:
        async def run() -> list[asyncpg.Record]:
            connection = await asyncpg.connect(self.database_url)
            try:
                return await connection.fetch(sql, *args)
            finally:
                await connection.close()

        return asyncio.run(run())


@contextmanager
def running_gateway() -> Iterator[Gateway]:
    fake = FakeProvider()
    with temporary_database() as database_url, serve(fake.app) as provider_url:
        provider = {"type": "openai", "base_url": provider_url, "api_key_env": "K"}
        # $1000 per million input tokens and $2000 output keep the sums easy:
        # the fake's 3 input and 2 output tokens cost $0.007.
        price = {"input": 1000, "output": 2000}
        config = GatewayConfig.model_validate(
            {
                "routing": {"retry_base_seconds": 0, "breaker_failure_threshold": 1000},
                "providers": {"fake": provider, "backup": provider},
                "aliases": {m: [{"provider": "fake", "model": m}] for m in BEHAVIOURS}
                | {
                    f"{m}-then-ok": [
                        {"provider": "fake", "model": m},
                        {"provider": "backup", "model": "ok"},
                    ]
                    for m in ("down", "bad-key", "breaks")
                },
                # Only requests with temperature 0 use the cache, so other tests don't meet it.
                "cached_aliases": ["ok", "breaks", "down-then-ok"],
                "prices_per_1m_usd": {
                    "fake": dict.fromkeys(BEHAVIOURS, price),
                    "backup": {"ok": price},
                },
            }
        )
        env = {"K": "key", "ADMIN_API_KEY": ADMIN_KEY, "DATABASE_URL": database_url}
        with serve(create_app(config, env, FakeAsyncRedis())) as url:
            yield Gateway(url, fake, database_url)
