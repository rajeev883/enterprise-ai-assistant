"""Each adapter's translation, checked against recorded-style provider responses."""

import json

import httpx
import pytest

from app.providers.anthropic import AnthropicProvider
from app.providers.base import (
    CompletionResult,
    ProviderRejected,
    ProviderTimeout,
    ProviderUnavailable,
    StreamEnd,
    TextDelta,
    Usage,
)
from app.providers.ollama import OllamaProvider
from app.providers.openai import OpenAIProvider

ADAPTERS = {"openai": OpenAIProvider, "anthropic": AnthropicProvider, "ollama": OllamaProvider}


def sse(*events):
    return "".join(f"data: {e if isinstance(e, str) else json.dumps(e)}\n\n" for e in events)


def openai_chunk(content=None, finish_reason=None):
    delta = {} if content is None else {"content": content}
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}]}


def anthropic_delta(text):
    return {
        "type": "content_block_delta",
        "index": 0,
        "delta": {"type": "text_delta", "text": text},
    }


ANTHROPIC_START = {"type": "message_start", "message": {"usage": {"input_tokens": 7}}}

COMPLETE_RESPONSES = {
    "openai": {
        "choices": [{"message": {"content": "Hello"}, "finish_reason": "length"}],
        "usage": {"prompt_tokens": 7, "completion_tokens": 2},
    },
    "anthropic": {
        "content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": "Hello"}],
        "stop_reason": "max_tokens",
        "usage": {"input_tokens": 3, "cache_read_input_tokens": 4, "output_tokens": 2},
    },
    "ollama": {
        "message": {"content": "Hello"},
        "done": True,
        "done_reason": "length",
        "prompt_eval_count": 7,
        "eval_count": 2,
    },
}

STREAMS = {
    "openai": sse(
        openai_chunk(""),
        openai_chunk("Hel"),
        openai_chunk("lo"),
        openai_chunk(finish_reason="stop"),
        {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 2}},
        "[DONE]",
    ),
    "anthropic": sse(
        ANTHROPIC_START,
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "ping"},
        anthropic_delta("Hel"),
        anthropic_delta("lo"),
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn"},
            "usage": {"output_tokens": 2},
        },
        {"type": "message_stop"},
    ),
    "ollama": "".join(
        json.dumps(line) + "\n"
        for line in (
            {"message": {"content": "Hel"}, "done": False},
            {"message": {"content": "lo"}, "done": False},
            {
                "message": {"content": ""},
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 7,
                "eval_count": 2,
            },
        )
    ),
}

CUT_OFF_STREAMS = {
    "openai": sse(openai_chunk("Hel")),
    "anthropic": sse(ANTHROPIC_START, anthropic_delta("Hel")),
    "ollama": json.dumps({"message": {"content": "Hel"}, "done": False}) + "\n",
}

ERRORS_IN_STREAM = {
    "openai": sse(openai_chunk("Hel"), {"error": {"message": "overloaded"}}),
    "anthropic": sse(
        ANTHROPIC_START,
        anthropic_delta("Hel"),
        {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}},
    ),
    "ollama": '{"message": {"content": "Hel"}, "done": false}\n{"error": "model crashed"}\n',
}


def make(name, client):
    return ADAPTERS[name](name, client, "http://upstream", "secret-key")


@pytest.mark.parametrize("name", ADAPTERS)
async def test_complete_returns_the_internal_format(name, client_for, request_):
    client = client_for(lambda _: httpx.Response(200, json=COMPLETE_RESPONSES[name]))
    result = await make(name, client).complete("m", request_)
    assert result == CompletionResult("Hello", "length", Usage(7, 2))


@pytest.mark.parametrize("name", ADAPTERS)
async def test_stream_yields_deltas_then_one_end(name, client_for, request_):
    client = client_for(lambda _: httpx.Response(200, text=STREAMS[name]))
    events = [e async for e in make(name, client).stream("m", request_)]
    assert events == [TextDelta("Hel"), TextDelta("lo"), StreamEnd("stop", Usage(7, 2))]


@pytest.mark.parametrize("name", ADAPTERS)
@pytest.mark.parametrize("bodies", [CUT_OFF_STREAMS, ERRORS_IN_STREAM])
async def test_broken_stream_raises_after_the_tokens_it_delivered(
    name, bodies, client_for, request_
):
    client = client_for(lambda _: httpx.Response(200, text=bodies[name]))
    received = []
    with pytest.raises(ProviderUnavailable):
        async for event in make(name, client).stream("m", request_):
            received.append(event)
    assert received == [TextDelta("Hel")]


async def _call(provider, request, streaming):
    if streaming:
        return [e async for e in provider.stream("m", request)]
    return await provider.complete("m", request)


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("name", ADAPTERS)
async def test_failures_become_typed_errors(name, streaming, client_for, request_):
    def timeout(_):
        raise httpx.ReadTimeout("slow")

    def refused(_):
        raise httpx.ConnectError("refused")

    cases = [
        (timeout, ProviderTimeout),
        (refused, ProviderUnavailable),
        (lambda _: httpx.Response(503, text="down"), ProviderUnavailable),
        (lambda _: httpx.Response(200, text="data: <html>"), ProviderUnavailable),
        (lambda _: httpx.Response(400, json={"error": {"message": "bad"}}), ProviderRejected),
    ]
    for handler, expected in cases:
        with pytest.raises(expected):
            await _call(make(name, client_for(handler)), request_, streaming)


async def test_refused_credentials_do_not_leak_the_provider_message(client_for, request_):
    leaky = {"error": {"message": "Incorrect API key provided: sk-abc123"}}
    client = client_for(lambda _: httpx.Response(401, json=leaky))
    with pytest.raises(ProviderRejected) as caught:
        await make("openai", client).complete("m", request_)
    assert "sk-abc123" not in caught.value.message


@pytest.mark.parametrize(
    ("message", "status"),
    [
        ("Your credit balance is too low to access the Anthropic API. Please go to Plans", 402),
        ("messages: at least one message is required", 400),
    ],
)
@pytest.mark.parametrize("streaming", [False, True])
async def test_anthropic_without_credit_is_not_the_callers_fault(
    message, status, streaming, client_for, request_
):
    body = {"type": "error", "error": {"type": "invalid_request_error", "message": message}}
    client = client_for(lambda _: httpx.Response(400, json=body))
    with pytest.raises(ProviderRejected) as caught:
        await _call(make("anthropic", client), request_, streaming)
    assert caught.value.status == status


@pytest.mark.parametrize(("code", "status"), [("rate_limit_exceeded", 429), ("too_big", 413)])
@pytest.mark.parametrize("streaming", [False, True])
async def test_a_413_for_a_token_quota_counts_as_a_rate_limit(
    code, status, streaming, client_for, request_
):
    # What Groq sends when one request is over the tokens-per-minute limit.
    body = {"error": {"message": "Request too large for model", "type": "tokens", "code": code}}
    client = client_for(lambda _: httpx.Response(413, json=body))
    with pytest.raises(ProviderRejected) as caught:
        await _call(make("openai", client), request_, streaming)
    assert caught.value.status == status


async def _sent(name, client_for, request):
    seen = []

    def handler(http_request):
        seen.append(http_request)
        return httpx.Response(200, json=COMPLETE_RESPONSES[name])

    await make(name, client_for(handler)).complete("m", request)
    return seen[0], json.loads(seen[0].content)


async def test_openai_request_body(client_for, request_):
    http_request, body = await _sent("openai", client_for, request_)
    assert http_request.url.path == "/chat/completions"
    assert http_request.headers["authorization"] == "Bearer secret-key"
    assert body == {
        "model": "m",
        "messages": [
            {"role": "system", "content": "Be brief."},
            {"role": "user", "content": "Hi"},
        ],
        "max_completion_tokens": 50,
        "temperature": 0.2,
        "stop": ["END"],
    }


async def test_anthropic_request_body(client_for, request_):
    http_request, body = await _sent("anthropic", client_for, request_)
    assert http_request.url.path == "/v1/messages"
    assert http_request.headers["x-api-key"] == "secret-key"
    assert http_request.headers["anthropic-version"] == "2026-10-21"
    assert body == {
        "model": "m",
        "max_tokens": 50,
        "system": "Be brief.",
        "messages": [{"role": "user", "content": "Hi"}],
        "stop_sequences": ["END"],
    }


async def test_ollama_request_body(client_for, request_):
    http_request, body = await _sent("ollama", client_for, request_)
    assert http_request.url.path == "/api/chat"
    assert body["stream"] is False
    assert body["options"] == {"num_predict": 50, "temperature": 0.2, "stop": ["END"]}


async def test_unicode_line_separator_inside_a_token_survives(client_for, request_):
    text = "a\u2028b"
    event = json.dumps(openai_chunk(text), ensure_ascii=False)
    body = sse(event, openai_chunk(finish_reason="stop"), "[DONE]").encode()
    client = client_for(lambda _: httpx.Response(200, content=body))
    events = [e async for e in make("openai", client).stream("m", request_)]
    assert events[0] == TextDelta(text)


async def test_stream_options_can_be_left_out(client_for, request_):
    bodies = []

    def answer(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, text=STREAMS["openai"])

    for wanted in (True, False):
        provider = OpenAIProvider(
            "p", client_for(answer), "http://upstream", "k", stream_usage_option=wanted
        )
        events = [event async for event in provider.stream("m", request_)]
        assert events[-1] == StreamEnd("stop", Usage(7, 2))
    assert ["stream_options" in body for body in bodies] == [True, False]


@pytest.mark.parametrize(
    "body",
    [
        {"success": False, "errors": [{"code": 3036, "message": "Out of neurons"}]},
        {"object": "error", "message": "Out of neurons"},
        {"status": 429, "title": "Too Many Requests", "detail": "Out of neurons"},
    ],
)
async def test_other_error_formats_keep_their_reason(client_for, request_, body):
    client = client_for(lambda _: httpx.Response(429, json=body))
    with pytest.raises(ProviderRejected, match="Out of neurons"):
        await make("openai", client).complete("m", request_)
