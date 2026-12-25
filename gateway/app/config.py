"""Loads config/models.yaml: the providers and the alias -> target chains."""

import os
import re
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "models.yaml"


# An env var inside a base_url, such as {CLOUDFLARE_ACCOUNT_ID}.
_PLACEHOLDER = re.compile(r"\{([A-Z_]+)\}")


class _Strict(BaseModel):
    # A typo in the config file should stop startup, not be ignored.
    model_config = ConfigDict(extra="forbid", frozen=True)


class ProviderConfig(_Strict):
    type: Literal["openai", "anthropic", "ollama"]
    base_url: str
    base_url_env: str | None = None
    api_key_env: str | None = None
    max_tokens_field: Literal["max_tokens", "max_completion_tokens"] = "max_completion_tokens"
    thought_signatures: bool = False
    default_max_tokens: Annotated[int, Field(gt=0)] | None = None
    empty_text_with_tool_calls: bool = False
    short_tool_call_ids: bool = False
    stream_usage_option: bool = True
    timeout_seconds: Annotated[float, Field(gt=0)] | None = None

    def resolve_base_url(self, env: Mapping[str, str]) -> str:
        override = env.get(self.base_url_env, "") if self.base_url_env else ""
        url = override or self.base_url
        return _PLACEHOLDER.sub(lambda name: env.get(name[1], "").strip(), url).rstrip("/")

    def resolve_api_key(self, env: Mapping[str, str]) -> str | None:
        return (env.get(self.api_key_env, "").strip() or None) if self.api_key_env else None

    def is_configured(self, env: Mapping[str, str]) -> bool:
        if any(not env.get(name, "").strip() for name in _PLACEHOLDER.findall(self.base_url)):
            return False
        return self.api_key_env is None or self.resolve_api_key(env) is not None


class Target(_Strict):
    """One provider and model pair in an alias's fallback chain."""

    provider: str
    model: str
    supports_sampling: bool = True
    supports_tools: bool = True
    extra_body: dict[str, Any] = Field(default_factory=dict)


class RoutingConfig(_Strict):
    max_attempts: Annotated[int, Field(ge=1)] = 2
    retry_base_seconds: Annotated[float, Field(ge=0)] = 0.5
    last_start_seconds: Annotated[float, Field(gt=0)] = 75
    breaker_failure_threshold: Annotated[int, Field(ge=1)] = 5
    breaker_cooldown_seconds: Annotated[float, Field(gt=0)] = 30


class Price(_Strict):
    input: Annotated[Decimal, Field(ge=0)]
    output: Annotated[Decimal, Field(ge=0)]


class GatewayConfig(_Strict):
    routing: RoutingConfig = RoutingConfig()
    providers: dict[str, ProviderConfig]
    aliases: dict[str, list[Target]]
    cached_aliases: frozenset[str] = frozenset()
    prices_per_1m_usd: dict[str, dict[str, Price]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_chains(self) -> Self:
        for alias, chain in self.aliases.items():
            if not chain:
                raise ValueError(f"alias '{alias}' has no targets")
            for target in chain:
                if target.provider not in self.providers:
                    raise ValueError(f"alias '{alias}' uses unknown provider '{target.provider}'")
                # Without a price, a team could spend on this model for free.
                if target.model not in self.prices_per_1m_usd.get(target.provider, {}):
                    raise ValueError(f"no price for {target.provider} model '{target.model}'")
        if unknown := self.cached_aliases - self.aliases.keys():
            raise ValueError(f"cached_aliases has unknown aliases: {', '.join(sorted(unknown))}")
        return self


def load_config(path: Path | None = None) -> GatewayConfig:
    path = path or Path(os.environ.get("GATEWAY_CONFIG") or DEFAULT_CONFIG_PATH)
    return GatewayConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
