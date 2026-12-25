"""The gateway's HTTP API. OpenAI-compatible, so callers only change their base URL."""

import json
import logging
import os
import time
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from contextlib import aclosing, asynccontextmanager
from typing import Any

import anyio
import asyncpg
import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from redis.asyncio import BlockingConnectionPool, Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff

from app import admin, status, telemetry, tracing
from app.auth import AdminDisabled, InvalidAdminKey, InvalidApiKey, Team, require_team
from app.breaker import CircuitBreaker
from app.budgets import (
    CACHE,
    BudgetExceeded,
    UsageRecord,
    check_budget,
    estimate_input_tokens,
    spend_by_team,
)
from app.cache import CacheControl, CachedAnswer, CacheStatus, ResponseCache, ttl_from
from app.config import GatewayConfig, load_config
from app.db import Pool, migrate, open_pool, sync_prices
from app.providers.base import (
    CompletionResult,
    ProviderError,
    ProviderRejected,
    ProviderTimeout,
    StreamEnd,
    StreamEvent,
    TextDelta,
    ToolCall,
)
from app.ratelimit import RateLimited, RateLimiter
from app.routing import (
    AllCircuitsOpen,
    AllProvidersFailed,
    NoProviderConfigured,
    Route,
    Router,
    ToolsNotSupported,
    UnknownAlias,
)
from app.schemas import ChatCompletionRequest, error_body, tool_call_body, usage_body

logger = logging.getLogger("gateway")


def create_app(
    config: GatewayConfig | None = None,
    env: Mapping[str, str] | None = None,
    redis: Redis | None = None,
) -> FastAPI:
    """Tests pass their own config, environment and Redis; production uses the defaults."""
    settings = os.environ if env is None else env

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        tracing.start_logs((settings.get("LOG_LEVEL") or "INFO").upper())
        tracing.start("gateway", settings)
        read_timeout = float(settings.get("PROVIDER_TIMEOUT_SECONDS") or 120)
        gateway_config = config or load_config()
        redis_client = redis or _connect_redis(settings)
        breaker = CircuitBreaker(redis_client, gateway_config.routing)
        # One shared client keeps provider connections open between requests.
        async with (
            await open_pool(settings) as pool,
            httpx.AsyncClient(
                timeout=httpx.Timeout(read_timeout, connect=5),
                # An LLM call holds its connection for seconds, so httpx's default
                # of 100 connections would cap the gateway at 10 requests a second
                # for 10 s answers. Few idle ones are kept, because the pool checks
                # each of them on every request, which is slow with hundreds.
                limits=httpx.Limits(max_connections=1000, max_keepalive_connections=20),
            ) as client,
        ):
            await migrate(pool)
            await sync_prices(pool, gateway_config)
            app.state.pool = pool
            app.state.breaker = breaker
            app.state.limiter = RateLimiter(redis_client)
            app.state.cache = ResponseCache(
                redis_client, gateway_config.cached_aliases, ttl_from(settings)
            )
            app.state.admin_key = settings.get("ADMIN_API_KEY", "").strip()
            app.state.router = Router(gateway_config, client, settings, breaker)
            app.state.started_at = int(time.time())
            logger.info("configured providers: %s", app.state.router.configured_providers)
            yield
        await redis_client.aclose()
        tracing.stop()

    app = FastAPI(title="LLM gateway", lifespan=lifespan)
    app.add_api_route("/health", health, methods=["GET"])
    app.add_api_route("/metrics", metrics, methods=["GET"], include_in_schema=False)
    app.add_api_route("/status", status.show, methods=["GET"])
    app.add_api_route(
        "/v1/models", list_models, methods=["GET"], dependencies=[Depends(require_team)]
    )
    app.add_api_route(
        "/v1/chat/completions", chat_completions, methods=["POST"], response_model=None
    )
    app.include_router(admin.router)
    app.add_exception_handler(RequestValidationError, _on_invalid_request)
    app.add_exception_handler(UnknownAlias, _on_unknown_alias)
    app.add_exception_handler(NoProviderConfigured, _on_no_provider)
    app.add_exception_handler(ToolsNotSupported, _on_tools_not_supported)
    app.add_exception_handler(AllCircuitsOpen, _on_all_circuits_open)
    app.add_exception_handler(AllProvidersFailed, _on_all_providers_failed)
    app.add_exception_handler(ProviderError, _on_provider_error)
    app.add_exception_handler(InvalidApiKey, _on_invalid_api_key)
    app.add_exception_handler(InvalidAdminKey, _on_invalid_admin_key)
    app.add_exception_handler(AdminDisabled, _on_admin_disabled)
    app.add_exception_handler(BudgetExceeded, _on_budget_exceeded)
    app.add_exception_handler(RateLimited, _on_rate_limited)
    app.add_exception_handler(HTTPException, _on_http_exception)
    for error in (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError):
        app.add_exception_handler(error, _on_database_down)
    tracing.trace_requests(app)
    return app


def _connect_redis(settings: Mapping[str, str]) -> Redis:
    # Short timeouts and no retries: if Redis is down, requests should carry on
    # without it instead of waiting for it.
    # The blocking pool makes a burst of requests queue briefly for a connection.
    # The default pool raises an error, which would skip their rate limits.
    pool = BlockingConnectionPool.from_url(
        settings.get("REDIS_URL") or "redis://localhost:6379/0",
        max_connections=50,
        timeout=0.5,
        socket_connect_timeout=0.5,
        socket_timeout=0.5,
        retry=Retry(NoBackoff(), 0),
    )
    return Redis.from_pool(pool)


async def health(request: Request) -> dict[str, Any]:
    """Liveness only: it does not call the providers."""
    return {"status": "ok", "configured_providers": request.app.state.router.configured_providers}


async def metrics(request: Request) -> Response:
    state = request.app.state
    await telemetry.refresh_circuit_state(state.breaker, state.router.configured_providers)
    telemetry.show_spend(await spend_by_team(state.pool))
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


async def list_models(request: Request) -> dict[str, Any]:
    state = request.app.state
    return {
        "object": "list",
        "data": [
            {"id": alias, "object": "model", "created": state.started_at, "owned_by": "gateway"}
            for alias in state.router.aliases
        ],
    }


async def chat_completions(body: ChatCompletionRequest, request: Request, caller: Team) -> Response:
    state = request.app.state
    router: Router = state.router
    internal = body.to_internal()
    estimate = estimate_input_tokens(internal)

    first_choice = router.chain(body.model)[0]  # an unknown alias shouldn't use up the rate limit
    record = UsageRecord(caller, body.model, estimate)
    try:
        with tracing.tracer.start_as_current_span("check budget and limits"):
            await check_budget(state.pool, caller)
            await state.limiter.take(caller.team_id, caller.rpm_limit, caller.tpm_limit, estimate)
    except BudgetExceeded:
        telemetry.observe_refusal(caller, "budget_exceeded")
        raise
    except RateLimited:
        telemetry.observe_refusal(caller, "rate_limited")
        raise

    cache: ResponseCache = state.cache
    control = CacheControl.parse(request.headers.get("cache-control", ""))
    key = cache.key(caller.team_id, body.model, first_choice, internal)
    if key and control.read:
        record.cached = await cache.get(key)
        telemetry.observe_cache(hit=record.cached is not None)
    save_as = key if control.write else None
    cache_status: CacheStatus = "hit" if record.cached else "miss" if save_as else "off"

    completion_id = f"chatcmpl-{uuid.uuid4().hex}"
    created = int(time.time())

    if not body.stream:
        try:
            if record.cached:
                result = _result_of(record.cached)
                record.status = "ok"
            else:
                record.route, result = await router.complete(body.model, internal)
                record.usage, record.status = result.usage, "ok"
                record.output_chars = len(result.text) + sum(
                    len(call.arguments) for call in result.tool_calls
                )
        finally:
            await _finish(record, state.pool, state.limiter)
        if save_as and record.route:
            await cache.save(save_as, record.route, result, record.cost_usd)
        message: dict[str, Any] = {"role": "assistant", "content": result.text}
        if result.tool_calls:
            message["content"] = result.text or None
            message["tool_calls"] = [tool_call_body(call) for call in result.tool_calls]
        return JSONResponse(
            {
                "id": completion_id,
                "object": "chat.completion",
                "created": created,
                "model": record.model,
                "choices": [
                    {
                        "index": 0,
                        "message": message,
                        "finish_reason": result.finish_reason,
                        "logprobs": None,
                    }
                ],
                "usage": usage_body(result.usage),
            },
            # Lets the agent service add up what one of its runs has cost.
            headers=_answer_headers(record, cache_status)
            | {"x-gateway-cost-usd": f"{record.cost_usd:f}"},
        )

    # This returns once the first token is in, so a failure before that point
    # fails over, or gives the caller a real error status instead of a 200.
    try:
        if record.cached:
            events = _replay(record.cached)
        else:
            record.route, events = await router.stream(body.model, internal)
    except BaseException:
        await _finish(record, state.pool, state.limiter)
        raise
    record.first_token_at = time.monotonic()
    chunk_base = {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": record.model,
    }
    include_usage = body.stream_options is not None and body.stream_options.include_usage
    return StreamingResponse(
        _sse(
            _recorded(events, record, state.pool, state.limiter, cache, save_as),
            record,
            chunk_base,
            include_usage,
        ),
        media_type="text/event-stream",
        # Stops nginx-style proxies from holding tokens back.
        headers=_answer_headers(record, cache_status)
        | {"cache-control": "no-cache", "x-accel-buffering": "no"},
    )


async def _recorded(
    events: AsyncGenerator[StreamEvent, None],
    record: UsageRecord,
    pool: Pool,
    limiter: RateLimiter,
    cache: ResponseCache,
    save_as: str | None,
) -> AsyncGenerator[StreamEvent, None]:
    """Pass a stream through and save its usage however it ends.

    The answer itself is kept for the cache only if the stream reached its end.
    """
    pieces: list[str] = []
    finish_reason = None
    record.status = "cancelled"  # unless the stream gets further than this
    try:
        async with aclosing(events):
            async for event in events:
                if isinstance(event, TextDelta):
                    record.output_chars += len(event.text)
                    if save_as:
                        pieces.append(event.text)
                elif isinstance(event, ToolCall):
                    record.output_chars += len(event.arguments)
                else:
                    record.usage, record.status = event.usage, "ok"
                    finish_reason = event.finish_reason
                yield event
    except ProviderError:
        record.status = "interrupted"
        raise
    finally:
        await _finish(record, pool, limiter)
    if save_as and record.route and record.usage and finish_reason:
        result = CompletionResult("".join(pieces), finish_reason, record.usage)
        await cache.save(save_as, record.route, result, record.cost_usd)


def _result_of(answer: CachedAnswer) -> CompletionResult:
    return CompletionResult(answer.text, "stop", answer.usage)  # only whole answers are saved


async def _replay(answer: CachedAnswer) -> AsyncGenerator[StreamEvent, None]:
    """A saved answer as a stream. In one piece: pretending to type would only add waiting."""
    yield TextDelta(answer.text)
    yield StreamEnd("stop", answer.usage)


async def _finish(record: UsageRecord, pool: Pool, limiter: RateLimiter) -> None:
    # Shielded, because a caller that disconnects cancels this request.
    with anyio.CancelScope(shield=True):
        await record.save(pool)
        usage = record.billable_usage()
        await limiter.settle(
            record.caller.team_id,
            record.caller.tpm_limit,
            record.estimated_input_tokens,
            usage.input_tokens + usage.output_tokens,
        )
    telemetry.observe_request(record, time.monotonic() - record.started)
    telemetry.describe_request(record)


def _answer_headers(record: UsageRecord, cache_status: CacheStatus) -> dict[str, str]:
    headers = {"x-gateway-cache": cache_status}
    if record.cached:
        return headers | {
            "x-gateway-provider": CACHE,
            "x-gateway-fallback": "false",
            "x-gateway-provider-ms": "0.0",
            "age": str(record.cached.age_seconds),
        }
    assert record.route is not None
    return headers | _route_headers(record.route)


def _route_headers(route: Route) -> dict[str, str]:
    headers = {
        "x-gateway-provider": route.provider.name,
        "x-gateway-fallback": "true" if route.is_fallback else "false",
        # Lets a caller, or the load test, work out what the gateway itself added.
        "x-gateway-provider-ms": f"{route.provider_seconds * 1000:.1f}",
    }
    if route.dropped_params:
        headers["x-gateway-dropped-params"] = ",".join(route.dropped_params)
    return headers


async def _sse(
    events: AsyncGenerator[StreamEvent, None],
    record: UsageRecord,
    chunk_base: dict[str, Any],
    include_usage: bool,
) -> AsyncIterator[str]:
    def chunk(delta: dict[str, Any], finish_reason: str | None = None) -> str:
        choice = {"index": 0, "delta": delta, "finish_reason": finish_reason}
        return _data(chunk_base | {"choices": [choice]})

    # aclosing() closes the provider connection if the caller disconnects, so
    # we stop paying for tokens nobody will read.
    async with aclosing(events):
        yield chunk({"role": "assistant", "content": ""})
        tool_calls = 0
        try:
            async for event in events:
                if isinstance(event, TextDelta):
                    yield chunk({"content": event.text})
                elif isinstance(event, ToolCall):
                    yield chunk({"tool_calls": [{"index": tool_calls} | tool_call_body(event)]})
                    tool_calls += 1
                else:
                    yield chunk({}, event.finish_reason)
            if include_usage and record.usage is not None:
                # The cost is known once the stream has ended and its usage is saved.
                usage = usage_body(record.usage) | {"cost_usd": f"{record.cost_usd:f}"}
                yield _data(chunk_base | {"choices": [], "usage": usage})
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


async def _on_tools_not_supported(_: Request, exc: Exception) -> JSONResponse:
    message = f"No configured model behind '{exc}' can use tools through this gateway"
    return JSONResponse(
        error_body(message, "invalid_request_error", "tools_not_supported", "tools"),
        status_code=400,
    )


async def _on_all_circuits_open(_: Request, exc: Exception) -> JSONResponse:
    message = f"Every provider for '{exc}' is failing. Try again shortly."
    return JSONResponse(error_body(message, "provider_error", "all_circuits_open"), status_code=503)


async def _on_all_providers_failed(_: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(
        error_body(str(exc), "provider_error", "all_providers_failed"), status_code=502
    )


async def _on_provider_error(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ProviderError)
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
            # The gateway's key, credit or model name is the problem.
            # Passing on a 401 would tell callers that *their* key is bad.
            code = "provider_misconfigured"
    return JSONResponse(
        error_body(exc.message, "provider_error", code), status_code=status, headers=headers
    )


async def _on_invalid_api_key(_: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(
        error_body("Missing or invalid API key", "invalid_request_error", "invalid_api_key"),
        status_code=401,
        headers={"www-authenticate": "Bearer"},
    )


async def _on_invalid_admin_key(_: Request, exc: Exception) -> JSONResponse:
    message = "Missing or invalid X-Admin-Key header"
    return JSONResponse(
        error_body(message, "invalid_request_error", "invalid_admin_key"), status_code=401
    )


async def _on_admin_disabled(_: Request, exc: Exception) -> JSONResponse:
    message = "Admin endpoints are off. Set ADMIN_API_KEY in .env to turn them on."
    return JSONResponse(
        error_body(message, "invalid_request_error", "admin_disabled"), status_code=403
    )


async def _on_budget_exceeded(_: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(
        error_body(str(exc), "insufficient_quota", "budget_exceeded"), status_code=402
    )


async def _on_rate_limited(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RateLimited)
    return JSONResponse(
        error_body(str(exc), "rate_limit_error", "rate_limit_exceeded"),
        status_code=429,
        headers={"retry-after": str(exc.retry_after_seconds)},
    )


async def _on_http_exception(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, HTTPException)
    return JSONResponse(
        error_body(str(exc.detail), "invalid_request_error"), status_code=exc.status_code
    )


async def _on_database_down(_: Request, exc: Exception) -> JSONResponse:
    # Without the database nobody can be authenticated or billed, so refuse.
    logger.error("database error: %s: %s", type(exc).__name__, exc)
    return JSONResponse(
        error_body("The gateway's database is unavailable", "api_error", "database_unavailable"),
        status_code=503,
    )


app = create_app()
