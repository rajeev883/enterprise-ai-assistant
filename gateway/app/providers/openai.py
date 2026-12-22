"""OpenAI Chat Completions, and any API that copies it (Gemini and Groq, for example)."""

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

_FINISH_REASONS: dict[str, FinishReason] = {"length": "length", "content_filter": "content_filter"}


class OpenAIProvider(Provider):
    def __init__(
        self,
        name: str,
        client: httpx.AsyncClient,
        base_url: str,
        api_key: str | None = None,
        max_tokens_field: str = "max_completion_tokens",
    ) -> None:
        super().__init__(name, client, base_url, api_key)
        self._max_tokens_field = max_tokens_field

    async def complete(self, model: str, request: CompletionRequest) -> CompletionResult:
        data = await self._post_json(
            "/chat/completions", self._body(model, request), self._headers()
        )
        with self._translate_errors():
            choice = data["choices"][0]
            return CompletionResult(
                text=choice["message"].get("content") or "",
                finish_reason=_FINISH_REASONS.get(choice["finish_reason"], "stop"),
                usage=_usage(data.get("usage")),
            )

    async def stream(self, model: str, request: CompletionRequest) -> AsyncIterator[StreamEvent]:
        body = self._body(model, request) | {
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        finish_reason: FinishReason | None = None
        usage = Usage()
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
                    if text := (choice.get("delta") or {}).get("content"):
                        yield TextDelta(text)
                    if reason := choice.get("finish_reason"):
                        finish_reason = _FINISH_REASONS.get(reason, "stop")
        if finish_reason is None:
            raise self._cut_off()
        yield StreamEnd(finish_reason, usage)

    def _raise_for_status(self, response: httpx.Response) -> None:
        try:
            super()._raise_for_status(response)
        except ProviderRejected as exc:
            # Groq sends a 413 when one request needs more tokens than the account
            # may use per minute. That is a quota, which another provider doesn't share.
            if exc.status == 413 and '"rate_limit_exceeded"' in response.text:
                exc.status = 429
            raise

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._api_key}"}

    def _body(self, model: str, request: CompletionRequest) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": model,
            "messages": [{"role": m.role, "content": m.content} for m in request.messages],
        }
        if request.max_tokens is not None:
            body[self._max_tokens_field] = request.max_tokens
        if request.temperature is not None:
            body["temperature"] = request.temperature
        if request.top_p is not None:
            body["top_p"] = request.top_p
        if request.stop:
            body["stop"] = request.stop
        return body | request.extra_body


def _usage(data: dict[str, Any] | None) -> Usage:
    data = data or {}
    prompt, completion = data.get("prompt_tokens", 0), data.get("completion_tokens", 0)
    # Some compatible APIs count billed thinking tokens in the total only.
    return Usage(prompt, max(completion, data.get("total_tokens", 0) - prompt))
