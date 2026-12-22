"""OpenAI Chat Completions, and any API that copies it (Gemini and Groq, for example)."""

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from app.providers.base import (
    CompletionRequest,
    CompletionResult,
    FinishReason,
    Message,
    Provider,
    ProviderRejected,
    ProviderUnavailable,
    StreamEnd,
    StreamEvent,
    TextDelta,
    ToolCall,
    Usage,
    function_schema,
    iter_sse_data,
    new_tool_call_id,
)

_FINISH_REASONS: dict[str, FinishReason] = {"length": "length", "content_filter": "content_filter"}
# Google's documented stand-in for a signature on a call that Gemini didn't make.
_NO_SIGNATURE = {"google": {"thought_signature": "skip_thought_signature_validator"}}


class OpenAIProvider(Provider):
    def __init__(
        self,
        name: str,
        client: httpx.AsyncClient,
        base_url: str,
        api_key: str | None = None,
        max_tokens_field: str = "max_completion_tokens",
        thought_signatures: bool = False,
    ) -> None:
        super().__init__(name, client, base_url, api_key)
        self._max_tokens_field = max_tokens_field
        self._thought_signatures = thought_signatures

    async def complete(self, model: str, request: CompletionRequest) -> CompletionResult:
        data = await self._post_json(
            "/chat/completions", self._body(model, request), self._headers()
        )
        with self._translate_errors():
            choice = data["choices"][0]
            partial = _PartialToolCalls()
            partial.add(choice["message"].get("tool_calls"))
            tool_calls = partial.finished()
            return CompletionResult(
                text=choice["message"].get("content") or "",
                finish_reason=_finish_reason(choice["finish_reason"], bool(tool_calls)),
                usage=_usage(data.get("usage")),
                tool_calls=tool_calls,
            )

    async def stream(self, model: str, request: CompletionRequest) -> AsyncIterator[StreamEvent]:
        body = self._body(model, request) | {
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        finish_reason: str | None = None
        usage = Usage()
        partial = _PartialToolCalls()
        async with self._post_stream("/chat/completions", body, self._headers()) as response:
            async for payload in iter_sse_data(response):
                if payload == "[DONE]":
                    break
                chunk = json.loads(payload)
                if "error" in chunk:
                    raise ProviderUnavailable(self.name, f"{self.name} failed while streaming")
                if chunk.get("usage"):
                    usage = _usage(chunk["usage"])
                # The usage chunk comes last and has an empty choices list.
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    if text := delta.get("content"):
                        yield TextDelta(text)
                    partial.add(delta.get("tool_calls"))
                    finish_reason = choice.get("finish_reason") or finish_reason
        if finish_reason is None:
            raise self._cut_off()
        tool_calls = partial.finished()
        for call in tool_calls:
            yield call
        yield StreamEnd(_finish_reason(finish_reason, bool(tool_calls)), usage)

    def _raise_for_status(self, response: httpx.Response) -> None:
        try:
            super()._raise_for_status(response)
        except ProviderRejected as exc:
            # Groq sends a 413 when one request needs more tokens than the account
            # may use per minute. That is a quota, which another provider doesn't share.
            if exc.status == 413 and '"rate_limit_exceeded"' in response.text:
                exc.status = 429
            # Groq sends a 400 when the model wrote a tool call it can't parse. The
            # request was fine, so another try or another model can succeed.
            if exc.status == 400 and '"failed_generation"' in response.text:
                raise ProviderUnavailable(
                    self.name, f"{self.name}'s model wrote an invalid tool call"
                ) from exc
            raise

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._api_key}"}

    def _body(self, model: str, request: CompletionRequest) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": model,
            "messages": [self._message(m) for m in request.messages],
        }
        if request.max_tokens is not None:
            body[self._max_tokens_field] = request.max_tokens
        if request.temperature is not None:
            body["temperature"] = request.temperature
        if request.top_p is not None:
            body["top_p"] = request.top_p
        if request.stop:
            body["stop"] = request.stop
        if request.tools:
            body["tools"] = [function_schema(tool) for tool in request.tools]
            body["tool_choice"] = request.tool_choice
        return body | request.extra_body

    def _message(self, message: Message) -> dict[str, Any]:
        if message.role == "tool":
            return {
                "role": "tool",
                "tool_call_id": message.tool_call_id,
                "content": message.content,
            }
        if not message.tool_calls:
            return {"role": message.role, "content": message.content}
        calls: list[dict[str, Any]] = []
        for call in message.tool_calls:
            function = {"name": call.name, "arguments": call.arguments}
            calls.append({"id": call.id, "type": "function", "function": function})
            if self._thought_signatures:
                # Gemini refuses a turn whose first call has no signature, which is
                # the case after a failover from another provider.
                extra = call.extra_content or (_NO_SIGNATURE if len(calls) == 1 else None)
                if extra:
                    calls[-1]["extra_content"] = extra
        return {"role": "assistant", "content": message.content or None, "tool_calls": calls}


class _PartialToolCalls:
    """Joins the pieces of tool calls. An unstreamed call is a single piece."""

    def __init__(self) -> None:
        self._calls: list[dict[str, Any]] = []
        self._at_index: dict[int, dict[str, Any]] = {}

    def add(self, pieces: list[dict[str, Any]] | None) -> None:
        for position, piece in enumerate(pieces or []):
            index = piece.get("index")
            index = position if index is None else index
            call = self._at_index.get(index)
            id_ = piece.get("id") or ""
            # Gemini has been seen to give parallel calls the same index, so a new id
            # starts a new call too.
            if call is None or (id_ and call["id"] and id_ != call["id"]):
                call = {"id": "", "name": "", "arguments": "", "extra_content": None}
                self._calls.append(call)
                self._at_index[index] = call
            function = piece.get("function") or {}
            call["id"] = id_ or call["id"]
            call["name"] = function.get("name") or call["name"]
            call["arguments"] += function.get("arguments") or ""
            call["extra_content"] = piece.get("extra_content") or call["extra_content"]

    def finished(self) -> tuple[ToolCall, ...]:
        return tuple(
            ToolCall(
                call["id"] or new_tool_call_id(),
                call["name"],
                call["arguments"] or "{}",
                call["extra_content"],
            )
            for call in self._calls
        )


def _finish_reason(reason: str, has_tool_calls: bool) -> FinishReason:
    # Some compatible APIs say "stop" when the model asks for a tool.
    return _FINISH_REASONS.get(reason) or ("tool_calls" if has_tool_calls else "stop")


def _usage(data: dict[str, Any] | None) -> Usage:
    data = data or {}
    prompt, completion = data.get("prompt_tokens", 0), data.get("completion_tokens", 0)
    # Some compatible APIs count billed thinking tokens in the total only.
    return Usage(prompt, max(completion, data.get("total_tokens", 0) - prompt))
