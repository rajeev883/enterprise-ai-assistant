"""Picks a provider for each request, retries failures and fails over.

For each target in the alias's chain:
  - skip it if the request has tools and the model can't use them
  - skip it if its circuit is open
  - on a connection error or 5xx, retry with backoff, then move on
  - on a timeout, move on. Only the last target is retried, because someone has
    already waited long and another provider is likelier to answer
  - on a 4xx, never retry. If the caller's request is at fault, stop, because
    every provider would refuse it. Otherwise (bad key, unknown model, rate
    limit) the problem is ours with this provider, so move on to the next one.
Nothing new is started once the request is routing.last_start_seconds old.
"""

import asyncio
import logging
import random
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import aclosing
from dataclasses import dataclass, replace
from functools import partial
from typing import TypeVar, cast

import httpx
from opentelemetry.trace import SpanKind, StatusCode, get_current_span

from app import tracing
from app.breaker import CircuitBreaker
from app.config import GatewayConfig, Target
from app.providers import build_provider
from app.providers.base import (
    CompletionRequest,
    CompletionResult,
    Provider,
    ProviderError,
    ProviderRejected,
    ProviderTimeout,
    StreamEvent,
)

logger = logging.getLogger("gateway")

T = TypeVar("T")

# Provider statuses that mean the caller's request itself is wrong.
CALLER_ERRORS = frozenset({400, 413, 422})


class UnknownAlias(Exception):
    pass


class NoProviderConfigured(Exception):
    pass


class ToolsNotSupported(Exception):
    pass


class AllCircuitsOpen(Exception):
    pass


class AllProvidersFailed(Exception):
    def __init__(self, errors: list[ProviderError]) -> None:
        super().__init__("All providers failed. " + "; ".join(e.message for e in errors))
        self.errors = errors


@dataclass(frozen=True, slots=True)
class Route:
    """The provider and model that served a request."""

    provider: Provider
    target: Target
    is_fallback: bool = False
    dropped_params: tuple[str, ...] = ()
    provider_seconds: float = 0.0  # spent on providers, failed attempts and retry delays included


class Router:
    def __init__(
        self,
        config: GatewayConfig,
        client: httpx.AsyncClient,
        env: Mapping[str, str],
        breaker: CircuitBreaker,
    ) -> None:
        self._aliases = config.aliases
        self._routing = config.routing
        self._breaker = breaker
        self._providers = {
            name: build_provider(name, provider, client, env)
            for name, provider in config.providers.items()
            if provider.is_configured(env)
        }

    @property
    def aliases(self) -> list[str]:
        return list(self._aliases)

    @property
    def configured_providers(self) -> list[str]:
        return list(self._providers)

    def chain(self, alias: str) -> list[Route]:
        """The alias's targets, in order, without the unconfigured providers."""
        targets = self._aliases.get(alias)
        if targets is None:
            raise UnknownAlias(alias)
        routes = [Route(self._providers[t.provider], t) for t in targets if self._has(t)]
        if not routes:
            raise NoProviderConfigured(alias)
        return [replace(route, is_fallback=i > 0) for i, route in enumerate(routes)]

    async def complete(
        self, alias: str, request: CompletionRequest
    ) -> tuple[Route, CompletionResult]:
        async def call(route: Route, prepared: CompletionRequest) -> CompletionResult:
            return await route.provider.complete(route.target.model, prepared)

        route, result = await self._first_success(alias, request, call)
        await self._breaker.record_success(route.provider.name)
        return route, result

    async def stream(
        self, alias: str, request: CompletionRequest
    ) -> tuple[Route, AsyncGenerator[StreamEvent, None]]:
        """Fail over until a provider sends its first event, then stay with it.

        A failure after that is raised from the returned generator. Switching
        provider at that point would join two different answers together.
        """
        events: AsyncGenerator[StreamEvent, None]

        async def call(route: Route, prepared: CompletionRequest) -> StreamEvent:
            nonlocal events
            # The adapters' stream() methods are async generators, which can be closed.
            events = cast(
                AsyncGenerator[StreamEvent, None],
                route.provider.stream(route.target.model, prepared),
            )
            return await anext(events)

        route, first = await self._first_success(alias, request, call)
        return route, self._rest_of_stream(route, first, events)

    async def _rest_of_stream(
        self, route: Route, first: StreamEvent, events: AsyncGenerator[StreamEvent, None]
    ) -> AsyncGenerator[StreamEvent, None]:
        provider = route.provider.name
        # Not made the current span: a generator can be closed from another task, and
        # OpenTelemetry can't restore the previous span from there.
        span = tracing.tracer.start_span(
            f"{_span_name(route)}: after the first token",
            kind=SpanKind.CLIENT,
            attributes=_span_attributes(route),
        )
        try:
            # aclosing() ends the provider call if the caller disconnects.
            async with aclosing(events):
                try:
                    yield first
                    async for event in events:
                        yield event
                except ProviderError as exc:
                    span.set_status(StatusCode.ERROR, exc.message)
                    await self._breaker.record_failure(provider)
                    raise
        finally:
            span.end()
        await self._breaker.record_success(provider)

    async def _first_success(
        self,
        alias: str,
        request: CompletionRequest,
        call: Callable[[Route, CompletionRequest], Awaitable[T]],
    ) -> tuple[Route, T]:
        errors: list[ProviderError] = []
        waited = 0.0
        deadline = time.monotonic() + self._routing.last_start_seconds

        async def traced_call(route: Route, prepared: CompletionRequest) -> T:
            with tracing.tracer.start_as_current_span(
                _span_name(route), kind=SpanKind.CLIENT, attributes=_span_attributes(route)
            ):
                return await call(route, prepared)

        routes = self.chain(alias)
        if request.tools:
            able = [route for route in routes if route.target.supports_tools]
            routes = [replace(route, is_fallback=i > 0) for i, route in enumerate(able)]
            if not routes:
                raise ToolsNotSupported(alias)
        for route in routes:
            name = route.provider.name
            if errors and time.monotonic() >= deadline:
                logger.warning("gave up: alias=%s, no time left for provider=%s", alias, name)
                break
            if not await self._breaker.allow(name):
                logger.info("skipped: alias=%s provider=%s circuit is open", alias, name)
                get_current_span().add_event("circuit open", {"gen_ai.provider.name": name})
                continue
            route, prepared = _fit_to_target(route, request)
            is_last = route.target is routes[-1].target
            start = time.monotonic()
            try:
                result = await self._with_retries(
                    name, partial(traced_call, route, prepared), is_last, deadline
                )
            except ProviderRejected as exc:
                if exc.status in CALLER_ERRORS:
                    raise
                errors.append(exc)
            except ProviderError as exc:
                errors.append(exc)
            else:
                logger.info(
                    "served: alias=%s provider=%s fallback=%s", alias, name, route.is_fallback
                )
                waited += time.monotonic() - start
                return replace(route, provider_seconds=waited), result
            waited += time.monotonic() - start
        if not errors:
            raise AllCircuitsOpen(alias)
        # One failure keeps its own status, such as 429 with Retry-After.
        raise errors[0] if len(errors) == 1 else AllProvidersFailed(errors)

    async def _with_retries(
        self,
        provider: str,
        call: Callable[[], Awaitable[T]],
        retry_timeouts: bool,
        deadline: float,
    ) -> T:
        attempt = 1
        while True:
            try:
                return await call()
            except ProviderRejected as exc:
                logger.warning("rejected: %s", exc.message)
                # The provider answered, so as far as the breaker goes it is up.
                await self._breaker.record_success(provider)
                raise
            except ProviderError as exc:
                logger.warning("attempt %d failed: %s", attempt, exc.message)
                circuit_open = await self._breaker.record_failure(provider)
                if isinstance(exc, ProviderTimeout) and not retry_timeouts:
                    raise
                out_of_tries = attempt >= self._routing.max_attempts
                if circuit_open or out_of_tries or time.monotonic() >= deadline:
                    raise
            # Full jitter: clients that failed together don't all retry together.
            await asyncio.sleep(
                random.uniform(0, self._routing.retry_base_seconds * 2 ** (attempt - 1))
            )
            attempt += 1

    def _has(self, target: Target) -> bool:
        return target.provider in self._providers


def _span_name(route: Route) -> str:
    return f"{route.provider.name} {route.target.model}"


def _span_attributes(route: Route) -> dict[str, str | bool]:
    return {
        "gen_ai.operation.name": "chat",
        "gen_ai.provider.name": route.provider.name,
        "gen_ai.request.model": route.target.model,
        "gateway.fallback": route.is_fallback,
    }


def _fit_to_target(route: Route, request: CompletionRequest) -> tuple[Route, CompletionRequest]:
    """Add the target's extra fields and drop settings its model would refuse."""
    dropped: tuple[str, ...] = ()
    if not (route.provider.supports_sampling and route.target.supports_sampling):
        dropped = tuple(n for n in ("temperature", "top_p") if getattr(request, n) is not None)
        request = replace(request, temperature=None, top_p=None)
    return (
        replace(route, dropped_params=dropped),
        replace(request, extra_body=route.target.extra_body),
    )
