"""Tool calling, translated to and from each provider's format."""

import json

import httpx
import pytest
from test_providers import ADAPTERS, ANTHROPIC_START, make, sse

from app.providers.base import (
    CompletionRequest,
    Message,
    ProviderUnavailable,
    StreamEnd,
    TextDelta,
    Tool,
    ToolCall,
    Usage,
)
from app.providers.openai import OpenAIProvider

SCHEMA = {"type": "object", "properties": {"q": {"type": "string"}}}
FUNCTION = {"name": "search", "description": "Search", "parameters": SCHEMA}
CALLS = (ToolCall("c1", "search", '{"q": "a"}'), ToolCall("c2", "search", '{"q": "b"}'))
REQUEST = CompletionRequest(
    messages=[
        Message("user", "Hi"),
        Message("assistant", "Looking.", CALLS),
        Message("tool", "one", tool_call_id="c1"),
        Message("tool", "two", tool_call_id="c2"),
    ],
    tools=[Tool("search", "Search", SCHEMA)],
)


def openai_call(index, id_=None, name=None, arguments=""):
    call = {"index": index, "function": {"arguments": arguments}}
    if id_:
        call |= {"id": id_, "type": "function"}
        call["function"]["name"] = name
    return call


def openai_delta(calls=None, finish_reason=None, **delta):
    if calls:
        delta["tool_calls"] = calls
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}]}


def anthropic_tool(index, id_, *pieces):
    block = {"type": "tool_use", "id": id_, "name": "search", "input": {}}
    yield {"type": "content_block_start", "index": index, "content_block": block}
    for piece in pieces:
        delta = {"type": "input_json_delta", "partial_json": piece}
        yield {"type": "content_block_delta", "index": index, "delta": delta}
    yield {"type": "content_block_stop", "index": index}


OLLAMA_CALLS = [
    {"id": "c1", "function": {"name": "search", "arguments": {"q": "a"}}},
    {"id": "c2", "function": {"name": "search", "arguments": {"q": "b"}}},
]

COMPLETE = {
    "openai": {
        "choices": [
            {
                "message": {
                    "content": "Looking.",
                    "tool_calls": [
                        openai_call(0, "c1", "search", '{"q": "a"}'),
                        openai_call(1, "c2", "search", '{"q": "b"}'),
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
        "usage": {"prompt_tokens": 7, "completion_tokens": 2},
    },
    "anthropic": {
        "content": [
            {"type": "text", "text": "Looking."},
            {"type": "tool_use", "id": "c1", "name": "search", "input": {"q": "a"}},
            {"type": "tool_use", "id": "c2", "name": "search", "input": {"q": "b"}},
        ],
        "stop_reason": "tool_use",
        "usage": {"input_tokens": 7, "output_tokens": 2},
    },
    "ollama": {
        "message": {"content": "Looking.", "tool_calls": OLLAMA_CALLS},
        "done": True,
        "done_reason": "stop",
        "prompt_eval_count": 7,
        "eval_count": 2,
    },
}

STREAMS = {
    "openai": sse(
        openai_delta(content="Looking."),
        openai_delta([openai_call(0, "c1", "search")]),
        openai_delta([openai_call(0, arguments='{"q": ')]),
        openai_delta([openai_call(0, arguments='"a"}')]),
        openai_delta([openai_call(1, "c2", "search", '{"q": "b"}')]),
        openai_delta(finish_reason="tool_calls"),
        {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 2}},
        "[DONE]",
    ),
    "anthropic": sse(
        ANTHROPIC_START,
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": "Looking."},
        },
        {"type": "content_block_stop", "index": 0},
        *anthropic_tool(1, "c1", '{"q": ', '"a"}'),
        *anthropic_tool(2, "c2", '{"q": "b"}'),
        {
            "type": "message_delta",
            "delta": {"stop_reason": "tool_use"},
            "usage": {"output_tokens": 2},
        },
        {"type": "message_stop"},
    ),
    "ollama": "".join(
        json.dumps(line) + "\n"
        for line in (
            {"message": {"content": "Looking."}, "done": False},
            {"message": {"content": "", "tool_calls": OLLAMA_CALLS}, "done": False},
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


@pytest.mark.parametrize("name", ADAPTERS)
async def test_tool_calls_come_back_in_the_internal_format(name, client_for):
    client = client_for(lambda _: httpx.Response(200, json=COMPLETE[name]))
    result = await make(name, client).complete("m", REQUEST)
    assert (result.text, result.tool_calls) == ("Looking.", CALLS)
    assert (result.finish_reason, result.usage) == ("tool_calls", Usage(7, 2))


@pytest.mark.parametrize("name", ADAPTERS)
async def test_streamed_tool_calls_arrive_whole(name, client_for):
    client = client_for(lambda _: httpx.Response(200, text=STREAMS[name]))
    events = [e async for e in make(name, client).stream("m", REQUEST)]
    assert events == [TextDelta("Looking."), *CALLS, StreamEnd("tool_calls", Usage(7, 2))]


async def test_parallel_calls_that_share_an_index_stay_apart(client_for):
    calls = [openai_call(0, "c1", "search", "{}"), openai_call(0, "c2", "search", "{}")]
    stream = sse(*(openai_delta([call]) for call in calls), openai_delta(finish_reason="stop"))
    client = client_for(lambda _: httpx.Response(200, text=stream))
    events = [e async for e in make("openai", client).stream("m", REQUEST)]
    assert [e.id for e in events if isinstance(e, ToolCall)] == ["c1", "c2"]


async def _body(provider_type, client_for, request, **options):
    seen = []

    def handler(http_request):
        seen.append(json.loads(http_request.content))
        return httpx.Response(200, json=COMPLETE[provider_type])

    client = client_for(handler)
    provider = ADAPTERS[provider_type]("p", client, "http://upstream", "key", **options)
    await provider.complete("m", request)
    return seen[0]


def _openai_call_out(id_, query):
    function = {"name": "search", "arguments": json.dumps({"q": query})}
    return {"id": id_, "type": "function", "function": function}


async def test_openai_tool_request(client_for):
    body = await _body("openai", client_for, REQUEST)
    assert body["tools"] == [{"type": "function", "function": FUNCTION}]
    assert body["tool_choice"] == "auto"
    assert body["messages"][1:] == [
        {
            "role": "assistant",
            "content": "Looking.",
            "tool_calls": [_openai_call_out("c1", "a"), _openai_call_out("c2", "b")],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "one"},
        {"role": "tool", "tool_call_id": "c2", "content": "two"},
    ]


async def test_anthropic_tool_request(client_for):
    body = await _body("anthropic", client_for, REQUEST)
    assert body["tools"] == [{"name": "search", "description": "Search", "input_schema": SCHEMA}]
    assert body["tool_choice"] == {"type": "auto"}
    assert body["messages"][1:] == [
        {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "Looking."},
                {"type": "tool_use", "id": "c1", "name": "search", "input": {"q": "a"}},
                {"type": "tool_use", "id": "c2", "name": "search", "input": {"q": "b"}},
            ],
        },
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "c1", "content": "one"},
                {"type": "tool_result", "tool_use_id": "c2", "content": "two"},
            ],
        },
    ]


async def test_ollama_tool_request(client_for):
    body = await _body("ollama", client_for, REQUEST)
    assert body["tools"] == [{"type": "function", "function": FUNCTION}]
    assert body["messages"][1]["tool_calls"] == [
        {"function": {"name": "search", "arguments": {"q": "a"}}},
        {"function": {"name": "search", "arguments": {"q": "b"}}},
    ]
    assert body["messages"][2] == {"role": "tool", "content": "one", "tool_name": "search"}


SIGNATURE = {"google": {"thought_signature": "abc"}}


async def test_a_gemini_signature_is_kept_and_sent_back(client_for):
    call = openai_call(0, "c1", "search", "{}") | {"extra_content": SIGNATURE}
    message = {"content": None, "tool_calls": [call]}
    # Gemini's endpoint may also say "stop" when it calls a tool.
    reply = {"choices": [{"message": message, "finish_reason": "stop"}]}
    client = client_for(lambda _: httpx.Response(200, json=reply))
    result = await make("openai", client).complete("m", REQUEST)
    assert result.finish_reason == "tool_calls"
    assert result.tool_calls[0].extra_content == SIGNATURE

    history = CompletionRequest([Message("assistant", "", result.tool_calls)])
    body = await _body("openai", client_for, history, thought_signatures=True)
    assert body["messages"][0]["tool_calls"][0]["extra_content"] == SIGNATURE
    # OpenAI and Groq don't know the field.
    body = await _body("openai", client_for, history)
    assert "extra_content" not in body["messages"][0]["tool_calls"][0]


async def test_gemini_gets_a_stand_in_signature_for_another_models_calls(client_for):
    body = await _body("openai", client_for, REQUEST, thought_signatures=True)
    first, second = body["messages"][1]["tool_calls"]
    assert first["extra_content"]["google"]["thought_signature"] == (
        "skip_thought_signature_validator"
    )
    assert "extra_content" not in second


async def test_a_tool_call_the_model_garbled_can_be_tried_again(client_for):
    error = {"message": "Failed to call a function.", "code": "tool_use_failed"}
    body = {"error": error | {"failed_generation": "<function=search{"}}
    client = client_for(lambda _: httpx.Response(400, json=body))
    with pytest.raises(ProviderUnavailable):
        await OpenAIProvider("groq", client, "http://upstream", "key").complete("m", REQUEST)


async def test_ids_are_shortened_alike_in_a_call_and_its_result(client_for):
    body = await _body("openai", client_for, REQUEST, short_tool_call_ids=True)
    calls = [call["id"] for call in body["messages"][1]["tool_calls"]]
    results = [m["tool_call_id"] for m in body["messages"] if m["role"] == "tool"]
    assert calls == results
    assert len(set(calls)) == 2
    assert all(len(id_) == 9 and id_.isalnum() for id_ in calls)

    own = CompletionRequest([Message("assistant", "", (ToolCall("D681PevKs", "t", "{}"),))])
    body = await _body("openai", client_for, own, short_tool_call_ids=True)
    assert body["messages"][0]["tool_calls"][0]["id"] == "D681PevKs"


async def test_text_beside_tool_calls_can_be_empty_instead_of_null(client_for):
    request = CompletionRequest([Message("assistant", "", (ToolCall("c1", "t", "{}"),))])
    body = await _body("openai", client_for, request)
    assert body["messages"][0]["content"] is None
    body = await _body("openai", client_for, request, empty_text_with_tool_calls=True)
    assert body["messages"][0]["content"] == ""
