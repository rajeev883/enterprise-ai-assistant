"""Settings, read from environment variables."""

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class Limits:
    """What one run may use before it is stopped."""

    supervisor_turns: int = 8
    tool_calls: int = 20
    tokens: int = 60_000


@dataclass(frozen=True)
class Settings:
    gateway_url: str = "http://localhost:8000/v1"
    gateway_api_key: str = ""
    # A gateway alias. The free plans count requests per model, so the agents and
    # document search can each be pointed at a different one.
    agent_model: str = "smart"
    rag_url: str = "http://localhost:8001"
    # How long a run waits in total when the gateway says to slow down.
    patience_seconds: float = 180
    limits: Limits = Limits()
    log_level: str = "INFO"

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "Settings":
        def text(name: str, default: str) -> str:
            return env.get(name, "").strip() or default

        limits = cls.limits
        return cls(
            gateway_url=text("GATEWAY_URL", cls.gateway_url).rstrip("/"),
            gateway_api_key=text("GATEWAY_API_KEY", ""),
            agent_model=text("AGENT_MODEL", cls.agent_model),
            rag_url=text("RAG_URL", cls.rag_url).rstrip("/"),
            patience_seconds=float(text("PATIENCE_SECONDS", str(cls.patience_seconds))),
            limits=Limits(
                supervisor_turns=int(text("MAX_SUPERVISOR_TURNS", str(limits.supervisor_turns))),
                tool_calls=int(text("MAX_TOOL_CALLS", str(limits.tool_calls))),
                tokens=int(text("MAX_RUN_TOKENS", str(limits.tokens))),
            ),
            log_level=text("LOG_LEVEL", cls.log_level).upper(),
        )
