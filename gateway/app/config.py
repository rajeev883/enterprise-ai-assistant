"""Loads config/models.yaml: the providers and the alias -> target chains."""

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "models.yaml"


class _Strict(BaseModel):
    # A typo in the config file should stop startup, not be ignored.
    model_config = ConfigDict(extra="forbid", frozen=True)


class ProviderConfig(_Strict):
    type: Literal["openai", "anthropic", "ollama"]
    base_url: str
    base_url_env: str | None = None
    api_key_env: str | None = None
    max_tokens_field: Literal["max_tokens", "max_completion_tokens"] = "max_completion_tokens"

    def resolve_base_url(self, env: Mapping[str, str]) -> str:
        override = env.get(self.base_url_env, "") if self.base_url_env else ""
        return (override or self.base_url).rstrip("/")

    def resolve_api_key(self, env: Mapping[str, str]) -> str | None:
        return (env.get(self.api_key_env, "").strip() or None) if self.api_key_env else None

    def is_configured(self, env: Mapping[str, str]) -> bool:
        return self.api_key_env is None or self.resolve_api_key(env) is not None


class Target(_Strict):
    """One provider and model pair in an alias's fallback chain."""

    provider: str
    model: str
    supports_sampling: bool = True
    extra_body: dict[str, Any] = Field(default_factory=dict)


class GatewayConfig(_Strict):
    providers: dict[str, ProviderConfig]
    aliases: dict[str, list[Target]]

    @model_validator(mode="after")
    def _check_chains(self) -> Self:
        for alias, chain in self.aliases.items():
            if not chain:
                raise ValueError(f"alias '{alias}' has no targets")
            for target in chain:
                if target.provider not in self.providers:
                    raise ValueError(f"alias '{alias}' uses unknown provider '{target.provider}'")
        return self


def load_config(path: Path | None = None) -> GatewayConfig:
    path = path or Path(os.environ.get("GATEWAY_CONFIG") or DEFAULT_CONFIG_PATH)
    return GatewayConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
