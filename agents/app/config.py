"""Settings, read from environment variables."""

from collections.abc import Mapping
from dataclasses import dataclass

MIN_SECRET = 32


@dataclass(frozen=True)
class Limits:
    """What one run may use before it is stopped."""

    supervisor_turns: int = 8
    tool_calls: int = 20
    tokens: int = 60_000


@dataclass(frozen=True)
class Settings:
    # For one person, if there is a login. 0 is no limit.
    tasks_per_day: int = 20
    tasks_at_once: int = 3
    gateway_url: str = "http://localhost:8000/v1"
    gateway_api_key: str = ""
    # Shared with the UI, which signs who is asking with it. Empty means one demo user.
    auth_secret: str = ""
    # A gateway alias. The free plans count requests per model, so the agents and
    # document search can each be pointed at a different one.
    agent_model: str = "smart"
    rag_url: str = "http://localhost:8001"
    database_url: str | None = None  # without it, PGHOST, PGUSER, ... are used
    redis_url: str = "redis://localhost:6379/1"
    chroma_host: str = "localhost"
    chroma_port: int = 8000
    # Addresses and domains that send_email may write to. The default is a domain
    # that nobody can own.
    allowed_recipients: tuple[str, ...] = ("example.com",)
    timeout_seconds: float = 300
    # How long a run waits in total when the gateway says to slow down.
    patience_seconds: float = 180
    limits: Limits = Limits()
    log_level: str = "INFO"

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "Settings":
        def text(name: str, default: str) -> str:
            return env.get(name, "").strip() or default

        auth_secret = text("AUTH_SECRET", "")
        if auth_secret and len(auth_secret) < MIN_SECRET:
            raise ValueError(f"AUTH_SECRET needs at least {MIN_SECRET} characters")
        limits = cls.limits
        return cls(
            gateway_url=text("GATEWAY_URL", cls.gateway_url).rstrip("/"),
            gateway_api_key=text("GATEWAY_API_KEY", ""),
            auth_secret=auth_secret,
            agent_model=text("AGENT_MODEL", cls.agent_model),
            rag_url=text("RAG_URL", cls.rag_url).rstrip("/"),
            database_url=env.get("DATABASE_URL") or None,
            redis_url=text("REDIS_URL", cls.redis_url),
            chroma_host=text("CHROMA_HOST", cls.chroma_host),
            chroma_port=int(text("CHROMA_PORT", str(cls.chroma_port))),
            allowed_recipients=tuple(
                entry.strip().lower()
                for entry in text("ALLOWED_RECIPIENTS", "example.com").split(",")
                if entry.strip()
            ),
            patience_seconds=float(text("PATIENCE_SECONDS", str(cls.patience_seconds))),
            tasks_per_day=int(text("TASKS_PER_DAY", str(cls.tasks_per_day))),
            tasks_at_once=int(text("TASKS_AT_ONCE", str(cls.tasks_at_once))),
            limits=Limits(
                supervisor_turns=int(text("MAX_SUPERVISOR_TURNS", str(limits.supervisor_turns))),
                tool_calls=int(text("MAX_TOOL_CALLS", str(limits.tool_calls))),
                tokens=int(text("MAX_RUN_TOKENS", str(limits.tokens))),
            ),
            log_level=text("LOG_LEVEL", cls.log_level).upper(),
        )
