"""The gateway's HTTP API. OpenAI-compatible, so callers only change their base URL."""

import json
import logging
import os
import time
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from contextlib import aclosing, asynccontextmanager
from typing import Any, cast

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse

from app.config import GatewayConfig, load_config
from app.providers.base import (
    ProviderError,
    ProviderRejected,
    ProviderTimeout,
    StreamEvent,
    TextDelta,
)
from app.routing import NoProviderConfigured, Router, UnknownAlias
from app.schemas import ChatCompletionRequest, error_body, usage_body

logger = logging.getLogger("gateway")


def create_app(
    config: GatewayConfig | None = None, env: Mapping[str, str] | None = None
) -> FastAPI:
    """Tests pass their own config and environment; production uses the defaults."""
    settings = os.environ if env is None else env

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        logging.basicConfig(level=(settings.get("LOG_LEVEL") or "INFO").upper())
        # httpx logs every request URL at INFO, which is noise here.
        logging.getLogger("httpx").setLevel(logging.WARNING)
        read_timeout = float(settings.get("PROVIDER_TIMEOUT_SECONDS") or 120)
        # One shared client keeps provider connections open between requests.
        async with httpx.AsyncClient(timeout=httpx.Timeout(read_timeout, connect=5)) as client:
            app.state.router = Router(config or load_config(), client, settings)
            app.state.started_at = int(time.time())
            logger.info("configured providers: %s", app.state.router.configured_providers)
            yield

    app = FastAPI(title="LLM gateway", lifespan=lifespan)
    app.add_api_route("/health", health, methods=["GET"])
    app.add_api_route("/v1/models", list_models, methods=["GET"])
    app.add_api_route(
        "/v1/chat/completions", chat_completions, methods=["POST"], response_model=None
    )
    app.add_exception_handler(RequestValidationError, _on_invalid_request)
    app.add_exception_handler(UnknownAlias, _on_unknown_alias)
    app.add_exception_handler(NoProviderConfigured, _on_no_provider)
    app.add_exception_handler(ProviderError, _on_provider_error)
    return app


async def health(request: Request) -> dict[str, Any]:
    """Liveness only: it does not call the providers."""
    return {"status": "ok", "configured_providers": request.app.state.router.configured_providers}


async def list_models(request: Request) -> dict[str, Any]:
    state = request.app.state
    return {
        "object": "list",
        "data": [
            {"id": alias, "object": "model", "created": state.started_at, "owned_by": "gateway"}
            for alias in state.router.aliases
        ],
    }


async def chat_completions(body: ChatCompletionRequest, request: Request) -> Response:
    route = request.app.state.router.resolve(body.model)
    internal, dropped = route.prepare(body.to_internal())
    provider, model = route.provider, route.target.model
    logger.info("alias=%s provider=%s stream=%s", body.model, provider.name, bool(body.stream))

    headers = {"x-gateway-provider": provider.name}
    if dropped:
        headers["x-gateway-dropped-params"] = ",".join(dropped)
    completion_id = f"chatcmpl-{uuid.uuid4().hex}"
    created = int(time.time())

    if not body.stream:
        result = await provider.complete(model, internal)
        return JSONResponse(
            {
                "id": completion_id,
                "object": "chat.completion",
                "created": created,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": result.text},
                        "finish_reason": result.finish_reason,
                        "logprobs": None,
                    }
                ],
                "usage": usage_body(result.usage),
            },
            headers=headers,
        )

    # The adapters' stream() methods are async generators, which can be closed.
    events = cast(AsyncGenerator[StreamEvent, None], provider.stream(model, internal))
    # Wait for the first event before sending the 200. A provider that fails
    # before its first token then still gives the caller a real error status.
    first = await anext(events)
    chunk_base = {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
    }
    include_usage = body.stream_options is not None and body.stream_options.include_usage
    return StreamingResponse(
        _sse(first, events, chunk_base, include_usage),
        media_type="text/event-stream",
        # Stops nginx-style proxies from holding tokens back.
        headers=headers | {"cache-control": "no-cache", "x-accel-buffering": "no"},
    )


async def _sse(
    first: StreamEvent,
    events: AsyncGenerator[StreamEvent, None],
    chunk_base: dict[str, Any],
    include_usage: bool,
) -> AsyncIterator[str]:
    def chunk(delta: dict[str, str], finish_reason: str | None = None) -> str:
        choice = {"index": 0, "delta": delta, "finish_reason": finish_reason}
        return _data(chunk_base | {"choices": [choice]})

    async def all_events() -> AsyncIterator[StreamEvent]:
        yield first
        async for event in events:
            yield event

    # aclosing() closes the provider connection if the caller disconnects, so
    # we stop paying for tokens nobody will read.
    async with aclosing(events):
        yield chunk({"role": "assistant", "content": ""})
        try:
            async for event in all_events():
                if isinstance(event, TextDelta):
                    yield chunk({"content": event.text})
                else:
                    yield chunk({}, event.finish_reason)
                    if include_usage:
                        yield _data(chunk_base | {"choices": [], "usage": usage_body(event.usage)})
            yield "data: [DONE]\n\n"
        except ProviderError as exc:
            # The 200 is already sent, so report the failure inside the stream.
            logger.warning("mid-stream failure: %s", exc.message)
            yield _data(error_body(exc.message, "provider_error", "stream_interrupted"))


def _data(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload)}\n\n"


# --- error responses, in OpenAI's format ---


async def _on_invalid_request(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    first = exc.errors()[0]
    param = ".".join(str(part) for part in first["loc"] if part != "body")
    if first["type"] == "extra_forbidden":
        message = f"'{param}' is not supported by this gateway"
    else:
        message = f"{param}: {first['msg']}" if param else first["msg"]
    return JSONResponse(
        error_body(message, "invalid_request_error", param=param or None), status_code=400
    )


async def _on_unknown_alias(request: Request, exc: Exception) -> JSONResponse:
    known = ", ".join(request.app.state.router.aliases)
    return JSONResponse(
        error_body(
            f"Unknown model '{exc}'. Available: {known}",
            "invalid_request_error",
            "model_not_found",
            "model",
        ),
        status_code=404,
    )


async def _on_no_provider(_: Request, exc: Exception) -> JSONResponse:
    message = f"No provider is configured for '{exc}'. Set a provider API key in .env."
    return JSONResponse(
        error_body(message, "provider_error", "no_provider_configured"), status_code=503
    )


async def _on_provider_error(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ProviderError)
    logger.warning("provider failure: %s", exc.message)
    status, code, headers = 502, "provider_unavailable", {}
    if isinstance(exc, ProviderTimeout):
        status, code = 504, "provider_timeout"
    elif isinstance(exc, ProviderRejected):
        if exc.status == 429:
            status, code = 429, "provider_rate_limited"
            headers = {"retry-after": exc.retry_after} if exc.retry_after else {}
        elif exc.status in (400, 413, 422):
            return JSONResponse(
                error_body(exc.message, "invalid_request_error", "provider_rejected"),
                status_code=400,
            )
        else:
            # 401, 403 and 404 mean the gateway's key or model name is wrong.
            # Passing on a 401 would tell callers that *their* key is bad.
            code = "provider_misconfigured"
    return JSONResponse(
        error_body(exc.message, "provider_error", code), status_code=status, headers=headers
    )


app = create_app()
