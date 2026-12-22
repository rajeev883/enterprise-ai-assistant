"""Anthropic Messages API."""

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from app.providers.base import (
    CompletionRequest,
    CompletionResult,
    FinishReason,
    Provider,
    ProviderRejected,
    ProviderUnavailable,
    StreamEnd,
    StreamEvent,
    TextDelta,
    Usage,
    iter_sse_data,
)

API_VERSION = "2026-10-21"
# Anthropic requires max_tokens; OpenAI does not. Used when the caller sets none.
DEFAULT_MAX_TOKENS = 16_000

_FINISH_REASONS: dict[str | None, FinishReason] = {
    "max_tokens": "length",
    "model_context_window_exceeded": "length",
    "refusal": "content_filter",
}


class AnthropicProvider(Provider):
    # This API version returns a 400 for temperature and top_p on every model.
    supports_sampling = False

    async def complete(self, model: str, request: CompletionRequest) -> CompletionResult:
        data = await self._post_json("/v1/messages", self._body(model, request), self._headers())
        with self._translate_errors():
            return CompletionResult(
                # Content can also hold thinking blocks, which callers don't see.
                text="".join(b["text"] for b in data["content"] if b["type"] == "text"),
                finish_reason=_FINISH_REASONS.get(data["stop_reason"], "stop"),
                usage=Usage(_input_tokens(data["usage"]), data["usage"]["output_tokens"]),
            )

    async def stream(self, model: str, request: CompletionRequest) -> AsyncIterator[StreamEvent]:
        body = self._body(model, request) | {"stream": True}
        input_tokens = output_tokens = 0
        stop_reason: str | None = None
        finished = False
        async with self._post_stream("/v1/messages", body, self._headers()) as response:
            async for payload in iter_sse_data(response):
                event = json.loads(payload)
                match event["type"]:
                    case "message_start":
                        input_tokens = _input_tokens(event["message"]["usage"])
                    case "content_block_delta" if event["delta"]["type"] == "text_delta":
                        yield TextDelta(event["delta"]["text"])
                    case "message_delta":
                        stop_reason = event["delta"].get("stop_reason")
                        output_tokens = event["usage"]["output_tokens"]
                    case "message_stop":
                        finished = True
                        break
                    case "error":
                        raise ProviderUnavailable(
                            self.name,
                            f"{self.name} failed while streaming: {event['error']['type']}",
                        )
        if not finished:
            raise self._cut_off()
        yield StreamEnd(
            _FINISH_REASONS.get(stop_reason, "stop"), Usage(input_tokens, output_tokens)
        )

    def _raise_for_status(self, response: httpx.Response) -> None:
        try:
            super()._raise_for_status(response)
        except ProviderRejected as exc:
            # An account without credit gets a 400, as if the request were wrong.
            # It is a billing problem, which another provider doesn't share.
            if exc.status == 400 and "credit balance is too low" in exc.message:
                exc.status = 402
            raise

    def _headers(self) -> dict[str, str]:
        return {"x-api-key": self._api_key or "", "anthropic-version": API_VERSION}

    def _body(self, model: str, request: CompletionRequest) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": model,
            "max_tokens": request.max_tokens or DEFAULT_MAX_TOKENS,
            "messages": [
                {"role": m.role, "content": m.content}
                for m in request.messages
                if m.role != "system"
            ],
        }
        # System text is a top-level field here, not a message.
        if system := "\n\n".join(m.content for m in request.messages if m.role == "system"):
            body["system"] = system
        if request.stop:
            body["stop_sequences"] = request.stop
        return body | request.extra_body


def _input_tokens(usage: dict[str, Any]) -> int:
    # input_tokens leaves out cached tokens, which OpenAI's prompt_tokens includes.
    return sum(
        usage.get(key) or 0
        for key in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    )
