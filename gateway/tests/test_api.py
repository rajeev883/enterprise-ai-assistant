"""End to end over real sockets: OpenAI SDK -> gateway -> fake provider."""

import asyncio
import json
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

import httpx
import openai
import pytest
import uvicorn
from fakeredis import FakeAsyncRedis
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from app.config import GatewayConfig
from app.main import create_app

MESSAGES = [{"role": "user", "content": "Hi"}]


class FakeProvider:
    """Speaks OpenAI's API. The requested model name picks the behaviour."""

    def __init__(self) -> None:
        self.app = FastAPI()
        self.app.post("/chat/completions")(self.chat)
        self.closed_early = threading.Event()

    async def chat(self, request: Request):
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
        if body.get("stream"):
            return StreamingResponse(self.tokens(body["model"]), media_type="text/event-stream")
        return {
            "choices": [{"message": {"content": "Hello there"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2},
        }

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


@pytest.fixture(scope="module")
def fake() -> FakeProvider:
    return FakeProvider()


@pytest.fixture(scope="module")
def gateway_url(fake) -> Iterator[str]:
    models = ["ok", "down", "bad-key", "rate-limited", "breaks", "endless"]
    with serve(fake.app) as provider_url:
        config = GatewayConfig.model_validate(
            {
                "routing": {"retry_base_seconds": 0, "breaker_failure_threshold": 1000},
                "providers": {
                    "fake": {"type": "openai", "base_url": provider_url, "api_key_env": "K"},
                    "backup": {"type": "openai", "base_url": provider_url, "api_key_env": "K"},
                },
                "aliases": {m: [{"provider": "fake", "model": m}] for m in models}
                | {
                    f"{m}-then-ok": [
                        {"provider": "fake", "model": m},
                        {"provider": "backup", "model": "ok"},
                    ]
                    for m in ("down", "bad-key", "breaks")
                },
            }
        )
        with serve(create_app(config, {"K": "key"}, FakeAsyncRedis())) as url:
            yield url


@pytest.fixture
def sdk(gateway_url) -> openai.OpenAI:
    return openai.OpenAI(base_url=f"{gateway_url}/v1", api_key="unused", max_retries=0)


def test_sdk_completion(sdk):
    reply = sdk.chat.completions.create(model="ok", messages=MESSAGES, temperature=0, max_tokens=9)
    assert reply.choices[0].message.content == "Hello there"
    assert reply.choices[0].finish_reason == "stop"
    assert reply.usage.total_tokens == 5


def test_sdk_stream_passes_tokens_through_as_they_arrive(sdk):
    stream = sdk.chat.completions.create(
        model="ok", messages=MESSAGES, stream=True, stream_options={"include_usage": True}
    )
    chunks = [(time.monotonic(), chunk) for chunk in stream]
    text = [(at, c.choices[0].delta.content) for at, c in chunks if c.choices]
    text = [(at, content) for at, content in text if content]
    assert [content for _, content in text] == ["Hello", " there"]
    # The fake provider waits 0.5 s between the two tokens. A gateway that
    # buffered the answer would deliver them together.
    assert text[1][0] - text[0][0] > 0.3
    assert chunks[-1][1].usage.total_tokens == 5


def test_usage_chunk_is_sent_only_when_asked_for(sdk):
    stream = sdk.chat.completions.create(model="ok", messages=MESSAGES, stream=True)
    assert all(chunk.choices for chunk in stream)


def test_sdk_lists_aliases_as_models(sdk):
    assert "ok" in [model.id for model in sdk.models.list()]


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    ("model", "status", "code"),
    [
        ("down", 502, "provider_unavailable"),
        ("bad-key", 502, "provider_misconfigured"),
        ("rate-limited", 429, "provider_rate_limited"),
        ("missing", 404, "model_not_found"),
    ],
)
def test_failures_before_the_first_token_get_a_real_status(sdk, stream, model, status, code):
    with pytest.raises(openai.APIStatusError) as caught:
        sdk.chat.completions.create(model=model, messages=MESSAGES, stream=stream)
    assert caught.value.status_code == status
    assert caught.value.code == code
    if status == 429:
        assert caught.value.response.headers["retry-after"] == "7"


def test_mid_stream_failure_reaches_the_sdk_as_an_error(sdk):
    received = []
    with pytest.raises(openai.APIError) as caught:
        for chunk in sdk.chat.completions.create(model="breaks", messages=MESSAGES, stream=True):
            received.append(chunk.choices[0].delta.content)
    assert received == ["", "Hello"]
    assert caught.value.code == "stream_interrupted"


def test_provider_stream_is_closed_when_the_caller_disconnects(sdk, fake):
    stream = sdk.chat.completions.create(model="endless", messages=MESSAGES, stream=True)
    next(iter(stream))
    stream.close()
    assert fake.closed_early.wait(timeout=5)


@pytest.mark.parametrize(
    ("change", "param"),
    [
        ({"messages": []}, "messages"),
        ({"temperature": 5}, "temperature"),
        ({"tools": []}, "tools"),
        ({"messages": [{"role": "user", "content": [{"type": "image_url"}]}]}, "messages"),
    ],
)
def test_invalid_requests_get_an_openai_style_400(gateway_url, change, param):
    body = {"model": "ok", "messages": MESSAGES} | change
    response = httpx.post(f"{gateway_url}/v1/chat/completions", json=body)
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["type"] == "invalid_request_error"
    assert error["param"].startswith(param)


def test_health(gateway_url):
    response = httpx.get(f"{gateway_url}/health")
    assert response.json() == {"status": "ok", "configured_providers": ["fake", "backup"]}


@pytest.mark.parametrize("alias", ["down-then-ok", "bad-key-then-ok"])
@pytest.mark.parametrize("stream", [False, True])
def test_sdk_gets_an_answer_when_the_primary_provider_fails(sdk, alias, stream):
    raw = sdk.chat.completions.with_raw_response.create(
        model=alias, messages=MESSAGES, stream=stream
    )
    assert raw.headers["x-gateway-provider"] == "backup"
    assert raw.headers["x-gateway-fallback"] == "true"
    reply = raw.parse()
    if stream:
        text = "".join(chunk.choices[0].delta.content or "" for chunk in reply)
    else:
        text = reply.choices[0].message.content
    assert text == "Hello there"


def test_no_failover_once_tokens_have_been_sent(sdk):
    text = ""
    with pytest.raises(openai.APIError):
        for chunk in sdk.chat.completions.create(
            model="breaks-then-ok", messages=MESSAGES, stream=True
        ):
            text += chunk.choices[0].delta.content or ""
    assert text == "Hello"
