import httpx
import pytest
from pydantic import ValidationError

from app.config import GatewayConfig, load_config
from app.providers.anthropic import AnthropicProvider
from app.providers.base import CompletionRequest, Message
from app.providers.openai import OpenAIProvider
from app.routing import NoProviderConfigured, Router, UnknownAlias


def router(env, config=None):
    return Router(config or load_config(), httpx.AsyncClient(), env)


def test_shipped_config_is_valid_and_has_the_spec_aliases():
    assert {"smart", "cheap"} <= load_config().aliases.keys()


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({"OPENAI_API_KEY": "k", "ANTHROPIC_API_KEY": "k"}, "openai"),
        ({"OPENAI_API_KEY": "", "ANTHROPIC_API_KEY": "k"}, "anthropic"),
        ({"GEMINI_API_KEY": "k"}, "gemini"),
        ({}, "ollama"),
    ],
)
def test_alias_uses_the_first_configured_provider(env, expected):
    assert router(env).resolve("smart").provider.name == expected


def test_gemini_reuses_the_openai_adapter():
    provider = router({"GEMINI_API_KEY": "k"}).resolve("cheap").provider
    assert isinstance(provider, OpenAIProvider)


def test_unknown_alias():
    with pytest.raises(UnknownAlias):
        router({}).resolve("gpt-4")


def test_no_configured_provider():
    config = GatewayConfig.model_validate(
        {
            "providers": {"openai": {"type": "openai", "base_url": "http://x", "api_key_env": "K"}},
            "aliases": {"smart": [{"provider": "openai", "model": "m"}]},
        }
    )
    with pytest.raises(NoProviderConfigured):
        router({}, config).resolve("smart")


def test_sampling_settings_are_dropped_and_reported_when_unsupported():
    route = router({"ANTHROPIC_API_KEY": "k"}).resolve("cheap")
    assert isinstance(route.provider, AnthropicProvider)
    request = CompletionRequest([Message("user", "Hi")], temperature=0.5)
    prepared, dropped = route.prepare(request)
    assert prepared.temperature is None
    assert dropped == ["temperature"]
    assert prepared.extra_body == {"thinking": {"type": "disabled"}}


@pytest.mark.parametrize(
    "aliases", [{"smart": []}, {"smart": [{"provider": "typo", "model": "m"}]}]
)
def test_bad_alias_config_is_refused(aliases):
    with pytest.raises(ValidationError):
        GatewayConfig.model_validate({"providers": {}, "aliases": aliases})
