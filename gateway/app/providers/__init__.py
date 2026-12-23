from collections.abc import Mapping

import httpx

from app.config import ProviderConfig
from app.providers.anthropic import AnthropicProvider
from app.providers.base import Provider
from app.providers.ollama import OllamaProvider
from app.providers.openai import OpenAIProvider


def build_provider(
    name: str, config: ProviderConfig, client: httpx.AsyncClient, env: Mapping[str, str]
) -> Provider:
    provider = _adapter(name, config, client, env)
    provider.timeout_seconds = config.timeout_seconds
    return provider


def _adapter(
    name: str, config: ProviderConfig, client: httpx.AsyncClient, env: Mapping[str, str]
) -> Provider:
    base_url = config.resolve_base_url(env)
    api_key = config.resolve_api_key(env)
    match config.type:
        case "openai":
            return OpenAIProvider(
                name,
                client,
                base_url,
                api_key,
                max_tokens_field=config.max_tokens_field,
                thought_signatures=config.thought_signatures,
                default_max_tokens=config.default_max_tokens,
                empty_text_with_tool_calls=config.empty_text_with_tool_calls,
                short_tool_call_ids=config.short_tool_call_ids,
                stream_usage_option=config.stream_usage_option,
            )
        case "anthropic":
            return AnthropicProvider(name, client, base_url, api_key)
        case "ollama":
            return OllamaProvider(name, client, base_url, api_key)
