"""Failover rules, with two scripted providers named "first" and "second"."""

import asyncio
import json

import httpx
import pytest

from app.breaker import CircuitBreaker
from app.config import GatewayConfig, ProviderConfig, load_config
from app.providers import build_provider
from app.providers.base import (
    CompletionRequest,
    Message,
    ProviderRejected,
    ProviderTimeout,
    ProviderUnavailable,
    Tool,
)
from app.providers.openai import OpenAIProvider
from app.routing import (
    AllCircuitsOpen,
    AllProvidersFailed,
    NoProviderConfigured,
    Router,
    ToolsNotSupported,
    UnknownAlias,
)

OK = {"choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}]}
REQUEST = CompletionRequest([Message("user", "Hi")], temperature=0.5)
COOLDOWN = 0.1
FREE = {"input": 0, "output": 0}


class Harness:
    """Each provider answers from a list of statuses or exceptions; the last one repeats."""

    def __init__(self, redis, first, second=(200,), threshold=100, attempts=3, last_start=60):
        self.scripts = {"first": list(first), "second": list(second)}
        self.calls = {"first": 0, "second": 0}
        config = GatewayConfig.model_validate(
            {
                "routing": {
                    "max_attempts": attempts,
                    "retry_base_seconds": 0,
                    "last_start_seconds": last_start,
                    "breaker_failure_threshold": threshold,
                    "breaker_cooldown_seconds": COOLDOWN,
                },
                "providers": {n: {"type": "openai", "base_url": f"http://{n}"} for n in self.calls},
                "aliases": {"smart": [{"provider": n, "model": "m"} for n in self.calls]},
                "prices_per_1m_usd": {n: {"m": FREE} for n in self.calls},
            }
        )
        client = httpx.AsyncClient(transport=httpx.MockTransport(self._answer))
        self.router = Router(config, client, {}, CircuitBreaker(redis, config.routing))

    def _answer(self, request):
        name = request.url.host
        script = self.scripts[name]
        self.calls[name] += 1
        step = script.pop(0) if len(script) > 1 else script[0]
        if isinstance(step, Exception):
            raise step
        return httpx.Response(step, json=OK if step == 200 else {"error": {"message": "no"}})

    async def served_by(self):
        route, _ = await self.router.complete("smart", REQUEST)
        return route.provider.name


async def test_healthy_primary_is_used_alone(redis):
    harness = Harness(redis, first=[200])
    route, result = await harness.router.complete("smart", REQUEST)
    assert (route.provider.name, route.is_fallback, result.text) == ("first", False, "hi")
    assert harness.calls == {"first": 1, "second": 0}


@pytest.mark.parametrize("failure", [500, 503, httpx.ConnectError("refused")])
async def test_a_passing_failure_is_retried_on_the_same_provider(redis, failure):
    harness = Harness(redis, first=[failure, 200])
    assert await harness.served_by() == "first"
    assert harness.calls == {"first": 2, "second": 0}


async def test_a_timeout_moves_on_without_a_retry(redis):
    harness = Harness(redis, first=[httpx.ReadTimeout("slow"), 200])
    assert await harness.served_by() == "second"
    assert harness.calls == {"first": 1, "second": 1}


async def test_a_timeout_of_the_last_provider_is_retried(redis):
    harness = Harness(redis, first=[401], second=[httpx.ReadTimeout("slow"), 200])
    assert await harness.served_by() == "second"
    assert harness.calls == {"first": 1, "second": 2}


async def test_nothing_new_is_started_for_an_old_request(redis):
    harness = Harness(redis, first=[503], last_start=1e-9)
    with pytest.raises(ProviderUnavailable):
        await harness.served_by()
    assert harness.calls == {"first": 1, "second": 0}


async def test_retry_delays_do_not_count_as_the_gateways_own_time(redis, monkeypatch):
    harness = Harness(redis, first=[503, 200])
    monkeypatch.setattr("app.routing.random.uniform", lambda *_: 0.2)
    route, _ = await harness.router.complete("smart", REQUEST)
    assert route.provider_seconds >= 0.2


async def test_a_provider_can_have_its_own_time_limit():
    limits = []

    def answer(request):
        limits.append(request.extensions["timeout"])
        return httpx.Response(200, json=OK)

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(answer), timeout=httpx.Timeout(120, connect=5)
    )
    for own in (30, None):
        config = ProviderConfig(type="openai", base_url="http://p", timeout_seconds=own)
        await build_provider("p", config, client, {}).complete("m", REQUEST)
    assert [(limit["connect"], limit["read"]) for limit in limits] == [(5, 30), (5, 120)]


async def test_fails_over_once_the_attempts_run_out(redis):
    harness = Harness(redis, first=[503])
    route, _ = await harness.router.complete("smart", REQUEST)
    assert (route.provider.name, route.is_fallback) == ("second", True)
    assert harness.calls == {"first": 3, "second": 1}


@pytest.mark.parametrize("status", [401, 402, 403, 404, 429])
async def test_gateway_side_4xx_moves_on_without_a_retry(redis, status):
    harness = Harness(redis, first=[status])
    assert await harness.served_by() == "second"
    assert harness.calls == {"first": 1, "second": 1}


@pytest.mark.parametrize("status", [400, 413, 422])
async def test_caller_side_4xx_stops_at_once(redis, status):
    harness = Harness(redis, first=[status])
    with pytest.raises(ProviderRejected):
        await harness.served_by()
    assert harness.calls == {"first": 1, "second": 0}


async def test_all_failures_are_reported_together(redis):
    harness = Harness(redis, first=[401], second=[httpx.ReadTimeout("slow")])
    with pytest.raises(AllProvidersFailed) as caught:
        await harness.served_by()
    assert [type(e) for e in caught.value.errors] == [ProviderRejected, ProviderTimeout]
    assert "first returned HTTP 401" in str(caught.value)
    assert "second timed out" in str(caught.value)


async def test_an_open_circuit_is_skipped_then_probed_and_closed(redis):
    harness = Harness(redis, first=[503, 503, 200], threshold=2, attempts=1)
    assert [await harness.served_by() for _ in range(3)] == ["second"] * 3
    assert harness.calls["first"] == 2  # the third request did not try it

    await asyncio.sleep(COOLDOWN + 0.02)
    assert await harness.served_by() == "first"
    assert await harness.served_by() == "first"


async def test_retries_stop_when_the_circuit_opens(redis):
    harness = Harness(redis, first=[503], threshold=2, attempts=5)
    assert await harness.served_by() == "second"
    assert harness.calls["first"] == 2


async def test_every_circuit_open(redis):
    harness = Harness(redis, first=[503], second=[503], threshold=1)
    with pytest.raises(AllProvidersFailed):
        await harness.served_by()
    with pytest.raises(AllCircuitsOpen):
        await harness.served_by()


async def test_mid_stream_failures_count_towards_the_circuit(redis):
    harness = Harness(redis, first=[200], threshold=2)
    chunk = b'data: {"choices": [{"delta": {"content": "x"}, "finish_reason": null}]}\n\n'
    harness.router._providers["first"]._client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=chunk))
    )
    for _ in range(2):
        route, events = await harness.router.stream("smart", REQUEST)
        assert route.provider.name == "first"
        with pytest.raises(ProviderUnavailable):
            [event async for event in events]
    assert await harness.served_by() == "second"


# --- alias resolution with the shipped config ---


def shipped(redis, env):
    config = load_config()
    return Router(config, httpx.AsyncClient(), env, CircuitBreaker(redis, config.routing))


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({"OPENAI_API_KEY": "k", "ANTHROPIC_API_KEY": "k"}, ["openai", "anthropic", "ollama"]),
        ({"OPENAI_API_KEY": "", "ANTHROPIC_API_KEY": "k"}, ["anthropic", "ollama"]),
        ({"GEMINI_API_KEY": "k"}, ["gemini", "ollama"]),
        ({}, ["ollama"]),
    ],
)
async def test_chain_leaves_out_unconfigured_providers(redis, env, expected):
    assert [r.provider.name for r in shipped(redis, env).chain("smart")] == expected


@pytest.mark.parametrize("alias", ["smart", "cheap", "private-smart", "private-cheap"])
async def test_bedrock_comes_before_the_limited_free_plans(redis, alias):
    env = {"BEDROCK_API_KEY": "k", "GEMINI_API_KEY": "k", "GROQ_API_KEY": "k"}
    names = [r.provider.name for r in shipped(redis, env).chain(alias)]
    assert names[0] == "bedrock"
    assert "groq" in names


@pytest.mark.parametrize("key", ["GEMINI_API_KEY", "GROQ_API_KEY"])
async def test_compatible_apis_reuse_the_openai_adapter(redis, key):
    chain = shipped(redis, {key: "k"}).chain("cheap")
    assert isinstance(chain[0].provider, OpenAIProvider)


@pytest.mark.parametrize(
    ("alias", "down", "answers"),
    [
        ("smart", "generativelanguage.googleapis.com", "groq"),
        ("cheap", "api.groq.com", "gemini"),
    ],
)
@pytest.mark.parametrize("failure", [429, 503])
async def test_gemini_and_groq_back_each_other_up(redis, alias, down, answers, failure):
    def answer(request):
        if request.url.host == down:
            return httpx.Response(failure, json={"error": {"message": "no"}})
        return httpx.Response(200, json=OK)

    config = load_config()
    no_wait = config.routing.model_copy(update={"retry_base_seconds": 0})
    config = config.model_copy(update={"routing": no_wait})
    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    env = {"GEMINI_API_KEY": "k", "GROQ_API_KEY": "k"}
    router = Router(config, client, env, CircuitBreaker(redis, config.routing))
    route, _ = await router.complete(alias, REQUEST)
    assert (route.provider.name, route.is_fallback) == (answers, True)


async def test_groq_request(redis):
    seen = []

    def answer(request):
        seen.append(request)
        return httpx.Response(200, json=OK)

    config = load_config()
    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    router = Router(config, client, {"GROQ_API_KEY": "k"}, CircuitBreaker(redis, config.routing))
    await router.complete("cheap", REQUEST)
    assert str(seen[0].url) == "https://api.groq.com/openai/v1/chat/completions"
    assert seen[0].headers["authorization"] == "Bearer k"
    body = json.loads(seen[0].content)
    assert (body["model"], body["reasoning_effort"]) == ("openai/gpt-oss-20b", "low")


@pytest.mark.parametrize(
    ("env", "url", "expected"),
    [
        (
            {"BEDROCK_API_KEY": "k"},
            "https://bedrock-mantle.ap-south-1.api.aws/v1/chat/completions",
            {"model": "openai.gpt-oss-120b", "max_completion_tokens": 4000},
        ),
        (
            {"CLOUDFLARE_API_TOKEN": "k", "CLOUDFLARE_ACCOUNT_ID": "abc"},
            "https://api.cloudflare.com/client/v4/accounts/abc/ai/v1/chat/completions",
            {"model": "@cf/openai/gpt-oss-120b", "max_tokens": 4000},
        ),
        (
            {"OPENROUTER_API_KEY": "k"},
            "https://openrouter.ai/api/v1/chat/completions",
            {
                "model": "prime-intellect/intellect-4:free",
                "models": ["recursive/flint-v1.1:free", "google/gemma-4-31b-it:free"],
                "reasoning": {"effort": "low"},
            },
        ),
        (
            {"NVIDIA_API_KEY": "k"},
            "https://integrate.api.nvidia.com/v1/chat/completions",
            {
                "model": "nvidia/nemotron-3-ultra-550b-a55b",
                "chat_template_kwargs": {"enable_thinking": False},
            },
        ),
        (
            {"CEREBRAS_API_KEY": "k"},
            "https://api.cerebras.ai/v1/chat/completions",
            {"model": "gpt-oss-120b"},
        ),
        (
            {"MISTRAL_API_KEY": "k"},
            "https://api.mistral.ai/v1/chat/completions",
            {"model": "mistral-small-2603", "reasoning_effort": "none"},
        ),
    ],
)
async def test_requests_to_the_other_compatible_providers(redis, env, url, expected):
    seen = []

    def answer(request):
        seen.append(request)
        return httpx.Response(200, json=OK)

    config = load_config()
    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    router = Router(config, client, env, CircuitBreaker(redis, config.routing))
    await router.complete("smart", REQUEST)
    assert str(seen[0].url) == url
    assert seen[0].headers["authorization"] == "Bearer k"
    body = json.loads(seen[0].content)
    del body["messages"], body["temperature"]
    assert body == expected


async def test_unknown_alias(redis):
    with pytest.raises(UnknownAlias):
        shipped(redis, {}).chain("gpt-4")


async def test_no_configured_provider(redis):
    config = GatewayConfig.model_validate(
        {
            "providers": {"openai": {"type": "openai", "base_url": "http://x", "api_key_env": "K"}},
            "aliases": {"smart": [{"provider": "openai", "model": "m"}]},
            "prices_per_1m_usd": {"openai": {"m": FREE}},
        }
    )
    router = Router(config, httpx.AsyncClient(), {}, CircuitBreaker(redis, config.routing))
    with pytest.raises(NoProviderConfigured):
        router.chain("smart")


async def test_sampling_settings_are_dropped_and_reported_when_unsupported(redis):
    config = load_config()
    seen = []

    def answer(request):
        seen.append(request.content)
        content = [{"type": "text", "text": "hi"}]
        usage = {"input_tokens": 1, "output_tokens": 1}
        return httpx.Response(
            200, json={"content": content, "stop_reason": "end_turn", "usage": usage}
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    env = {"ANTHROPIC_API_KEY": "k"}
    router = Router(config, client, env, CircuitBreaker(redis, config.routing))
    route, _ = await router.complete("cheap", REQUEST)
    assert route.dropped_params == ("temperature",)
    assert b"temperature" not in seen[0]
    assert b'"thinking":{"type":"disabled"}' in seen[0]


def _with_tool_support(redis, supported):
    providers = {n: {"type": "openai", "base_url": f"http://{n}"} for n in supported}
    targets = [
        {"provider": n, "model": "m", "supports_tools": able} for n, able in supported.items()
    ]
    config = GatewayConfig.model_validate(
        {
            "providers": providers,
            "aliases": {"smart": targets},
            "prices_per_1m_usd": {n: {"m": FREE} for n in supported},
        }
    )
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=OK))
    )
    return Router(config, client, {}, CircuitBreaker(redis, config.routing))


async def test_a_request_with_tools_skips_models_that_cannot_use_them(redis):
    router = _with_tool_support(redis, {"first": False, "second": True})
    with_tools = CompletionRequest([Message("user", "Hi")], tools=[Tool("t", "", {})])
    route, _ = await router.complete("smart", with_tools)
    # Nothing failed, so this doesn't count as a fallback.
    assert (route.provider.name, route.is_fallback) == ("second", False)
    route, _ = await router.complete("smart", REQUEST)
    assert route.provider.name == "first"


async def test_tools_without_any_able_model_are_refused(redis):
    router = _with_tool_support(redis, {"first": False})
    with pytest.raises(ToolsNotSupported):
        await router.complete(
            "smart", CompletionRequest([Message("user", "Hi")], tools=[Tool("t", "", {})])
        )
