"""End to end over real sockets: OpenAI SDK -> gateway -> fake provider."""

import time

import httpx
import openai
import pytest

MESSAGES = [{"role": "user", "content": "Hi"}]


@pytest.fixture(scope="module")
def key(gateway) -> str:
    return gateway.new_team()[1]


@pytest.fixture
def sdk(gateway, key) -> openai.OpenAI:
    return gateway.sdk(key)


def test_sdk_completion(sdk):
    reply = sdk.chat.completions.create(model="ok", messages=MESSAGES, temperature=0, max_tokens=9)
    assert reply.choices[0].message.content == "Hello there"
    assert reply.choices[0].finish_reason == "stop"
    assert reply.usage.total_tokens == 5


def test_the_cost_is_in_a_header(sdk):
    raw = sdk.chat.completions.with_raw_response.create(model="ok", messages=MESSAGES)
    assert float(raw.headers["x-gateway-cost-usd"]) == pytest.approx(0.007)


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
    assert float(chunks[-1][1].usage.cost_usd) == pytest.approx(0.007)


TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "add",
            "description": "Add one",
            "parameters": {"type": "object", "properties": {"a": {"type": "integer"}}},
        },
    }
]


def test_sdk_tool_call_and_its_result(sdk):
    reply = sdk.chat.completions.create(model="ok", messages=MESSAGES, tools=TOOLS)
    assert reply.choices[0].finish_reason == "tool_calls"
    message = reply.choices[0].message
    assert message.content is None
    assert (message.tool_calls[0].function.name, message.tool_calls[0].function.arguments) == (
        "add",
        '{"a": 1}',
    )
    result = {"role": "tool", "tool_call_id": message.tool_calls[0].id, "content": "2"}
    # The SDK's own message object goes back as it is, as OpenAI's guide does it.
    reply = sdk.chat.completions.create(
        model="ok",
        messages=[*MESSAGES, message.model_dump(exclude_none=True), result],
        tools=TOOLS,
    )
    assert reply.choices[0].message.content == "Hello there"


def test_sdk_streamed_tool_call(sdk):
    stream = sdk.chat.completions.create(model="ok", messages=MESSAGES, tools=TOOLS, stream=True)
    choices = [chunk.choices[0] for chunk in stream]
    calls = [call for choice in choices for call in choice.delta.tool_calls or []]
    assert [(c.index, c.id, c.function.name, c.function.arguments) for c in calls] == [
        (0, "call_1", "add", '{"a": 1}')
    ]
    assert choices[-1].finish_reason == "tool_calls"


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


def test_provider_stream_is_closed_when_the_caller_disconnects(sdk, gateway):
    stream = sdk.chat.completions.create(model="endless", messages=MESSAGES, stream=True)
    next(iter(stream))
    stream.close()
    assert gateway.provider.closed_early.wait(timeout=5)


@pytest.mark.parametrize(
    ("change", "param"),
    [
        ({"messages": []}, "messages"),
        ({"temperature": 5}, "temperature"),
        ({"tools": []}, "tools"),
        ({"tools": TOOLS, "tool_choice": "required"}, "tool_choice"),
        ({"messages": [{"role": "tool", "content": "2"}]}, "messages"),
        ({"messages": [{"role": "assistant"}]}, "messages"),
        (
            {
                "messages": [
                    {
                        "role": "assistant",
                        "tool_calls": [{"id": "1", "function": {"name": "a", "arguments": "{"}}],
                    }
                ]
            },
            "messages",
        ),
        ({"messages": [{"role": "user", "content": [{"type": "image_url"}]}]}, "messages"),
    ],
)
def test_invalid_requests_get_an_openai_style_400(gateway, key, change, param):
    body = {"model": "ok", "messages": MESSAGES} | change
    response = httpx.post(
        f"{gateway.url}/v1/chat/completions",
        json=body,
        headers={"Authorization": f"Bearer {key}"},
    )
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["type"] == "invalid_request_error"
    assert error["param"].startswith(param)


def test_health(gateway):
    response = httpx.get(f"{gateway.url}/health")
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
