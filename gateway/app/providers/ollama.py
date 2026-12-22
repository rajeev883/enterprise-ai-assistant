"""Ollama's native chat API, for models running locally."""

from collections.abc import AsyncIterator
from typing import Any

from app.providers.base import (
    CompletionRequest,
    CompletionResult,
    FinishReason,
    Provider,
    ProviderUnavailable,
    StreamEnd,
    StreamEvent,
    TextDelta,
    Usage,
    iter_ndjson,
)


class OllamaProvider(Provider):
    async def complete(self, model: str, request: CompletionRequest) -> CompletionResult:
        data = await self._post_json("/api/chat", self._body(model, request, stream=False))
        with self._translate_errors():
            return CompletionResult(data["message"]["content"], _finish_reason(data), _usage(data))

    async def stream(self, model: str, request: CompletionRequest) -> AsyncIterator[StreamEvent]:
        end: StreamEnd | None = None
        body = self._body(model, request, stream=True)
        async with self._post_stream("/api/chat", body) as response:
            # One JSON object per line, not server-sent events.
            async for chunk in iter_ndjson(response):
                if "error" in chunk:
                    raise ProviderUnavailable(
                        self.name, f"{self.name} failed while streaming: {chunk['error']}"
                    )
                if text := (chunk.get("message") or {}).get("content"):
                    yield TextDelta(text)
                if chunk.get("done"):
                    end = StreamEnd(_finish_reason(chunk), _usage(chunk))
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
        return {
            "model": model,
            "messages": [{"role": m.role, "content": m.content} for m in request.messages],
            "stream": stream,
            "options": {key: value for key, value in options.items() if value is not None},
        } | request.extra_body


def _finish_reason(data: dict[str, Any]) -> FinishReason:
    return "length" if data.get("done_reason") == "length" else "stop"


def _usage(data: dict[str, Any]) -> Usage:
    # Ollama leaves prompt_eval_count out when the prompt was already cached.
    return Usage(data.get("prompt_eval_count", 0), data.get("eval_count", 0))
