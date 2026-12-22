"""Ollama's native chat API, for models running locally."""

import json
from collections.abc import AsyncIterator
from typing import Any

from app.providers.base import (
    CompletionRequest,
    CompletionResult,
    FinishReason,
    Message,
    Provider,
    ProviderUnavailable,
    StreamEnd,
    StreamEvent,
    TextDelta,
    ToolCall,
    Usage,
    function_schema,
    iter_ndjson,
    new_tool_call_id,
)


class OllamaProvider(Provider):
    async def complete(self, model: str, request: CompletionRequest) -> CompletionResult:
        data = await self._post_json("/api/chat", self._body(model, request, stream=False))
        with self._translate_errors():
            calls = _tool_calls(data["message"])
            return CompletionResult(
                data["message"]["content"],
                _finish_reason(data, bool(calls)),
                _usage(data),
                calls,
            )

    async def stream(self, model: str, request: CompletionRequest) -> AsyncIterator[StreamEvent]:
        end: StreamEnd | None = None
        called_tools = False
        body = self._body(model, request, stream=True)
        async with self._post_stream("/api/chat", body) as response:
            # One JSON object per line, not server-sent events.
            async for chunk in iter_ndjson(response):
                if "error" in chunk:
                    raise ProviderUnavailable(
                        self.name, f"{self.name} failed while streaming: {chunk['error']}"
                    )
                message = chunk.get("message") or {}
                if text := message.get("content"):
                    yield TextDelta(text)
                for call in _tool_calls(message):
                    called_tools = True
                    yield call
                if chunk.get("done"):
                    end = StreamEnd(_finish_reason(chunk, called_tools), _usage(chunk))
                    break
        if end is None:
            raise self._cut_off()
        yield end

    def _body(self, model: str, request: CompletionRequest, *, stream: bool) -> dict[str, Any]:
        options = {
            "num_predict": request.max_tokens,
            "temperature": request.temperature,
            "top_p": request.top_p,
            "stop": request.stop or None,
        }
        body: dict[str, Any] = {
            "model": model,
            "messages": _messages(request.messages),
            "stream": stream,
            "options": {key: value for key, value in options.items() if value is not None},
        }
        # Ollama has no tool_choice, so "none" means not offering the tools.
        if request.tools and request.tool_choice == "auto":
            body["tools"] = [function_schema(tool) for tool in request.tools]
        return body | request.extra_body


def _messages(messages: list[Message]) -> list[dict[str, Any]]:
    names = {call.id: call.name for message in messages for call in message.tool_calls}
    converted: list[dict[str, Any]] = []
    for message in messages:
        entry: dict[str, Any] = {"role": message.role, "content": message.content}
        if message.role == "tool":
            entry["tool_name"] = names.get(message.tool_call_id, "")
        if message.tool_calls:
            # Arguments are an object here, not a string of JSON.
            entry["tool_calls"] = [
                {"function": {"name": call.name, "arguments": json.loads(call.arguments)}}
                for call in message.tool_calls
            ]
        converted.append(entry)
    return converted


def _tool_calls(message: dict[str, Any]) -> tuple[ToolCall, ...]:
    return tuple(
        ToolCall(
            call.get("id") or new_tool_call_id(),
            call["function"]["name"],
            json.dumps(call["function"].get("arguments") or {}),
        )
        for call in message.get("tool_calls") or []
    )


def _finish_reason(data: dict[str, Any], called_tools: bool) -> FinishReason:
    if data.get("done_reason") == "length":
        return "length"
    return "tool_calls" if called_tools else "stop"


def _usage(data: dict[str, Any]) -> Usage:
    # Ollama leaves prompt_eval_count out when the prompt was already cached.
    return Usage(data.get("prompt_eval_count", 0), data.get("eval_count", 0))
