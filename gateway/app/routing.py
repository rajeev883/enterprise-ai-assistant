"""Turns an alias into the provider call to make.

For now this picks the first target whose provider is configured. Retries,
failover and the circuit breaker (requirements 7 to 9) will be added here.
"""

from collections.abc import Mapping
from dataclasses import dataclass, replace

import httpx

from app.config import GatewayConfig, Target
from app.providers import build_provider
from app.providers.base import CompletionRequest, Provider


class UnknownAlias(Exception):
    pass


class NoProviderConfigured(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Route:
    provider: Provider
    target: Target

    def prepare(self, request: CompletionRequest) -> tuple[CompletionRequest, list[str]]:
        """Fit the request to this target. Also returns the names of dropped settings."""
        dropped: list[str] = []
        if not (self.provider.supports_sampling and self.target.supports_sampling):
            dropped = [n for n in ("temperature", "top_p") if getattr(request, n) is not None]
            request = replace(request, temperature=None, top_p=None)
        return replace(request, extra_body=self.target.extra_body), dropped


class Router:
    def __init__(
        self, config: GatewayConfig, client: httpx.AsyncClient, env: Mapping[str, str]
    ) -> None:
        self._aliases = config.aliases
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

    def resolve(self, alias: str) -> Route:
        chain = self._aliases.get(alias)
        if chain is None:
            raise UnknownAlias(alias)
        for target in chain:
            if provider := self._providers.get(target.provider):
                return Route(provider, target)
        raise NoProviderConfigured(alias)
