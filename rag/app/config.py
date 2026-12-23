"""Settings, read from environment variables."""

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from app.chunking import ChunkSettings


@dataclass(frozen=True)
class Settings:
    database_url: str | None = None  # without it, asyncpg reads PGHOST, PGUSER, ...
    chroma_host: str = "localhost"
    chroma_port: int = 8000
    index_dir: Path = Path("data")
    gateway_url: str = "http://localhost:8000/v1"
    gateway_api_key: str = ""
    answer_model: str = "smart"
    verify_model: str = "cheap"
    # For text that must not end up as training data.
    private_answer_model: str = "private-smart"
    private_verify_model: str = "private-cheap"
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    reranker_model: str = "cross-encoder/ms-marco-MiniLM-L6-v2"
    chunks: ChunkSettings = ChunkSettings()
    passages: int = 8  # how many reranked passages the answer may use
    auth_secret: str = ""  # shared with the UI, which signs who is asking
    log_level: str = "INFO"

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "Settings":
        def text(name: str, default: str) -> str:
            return env.get(name, "").strip() or default

        strategy = text("CHUNK_STRATEGY", "structure")
        if strategy not in ("structure", "fixed"):
            raise ValueError("CHUNK_STRATEGY must be 'structure' or 'fixed'")
        return cls(
            database_url=env.get("DATABASE_URL") or None,
            chroma_host=text("CHROMA_HOST", cls.chroma_host),
            chroma_port=int(text("CHROMA_PORT", str(cls.chroma_port))),
            index_dir=Path(text("INDEX_DIR", str(cls.index_dir))),
            gateway_url=text("GATEWAY_URL", cls.gateway_url).rstrip("/"),
            gateway_api_key=text("GATEWAY_API_KEY", ""),
            answer_model=text("ANSWER_MODEL", cls.answer_model),
            verify_model=text("VERIFY_MODEL", cls.verify_model),
            private_answer_model=text("PRIVATE_ANSWER_MODEL", cls.private_answer_model),
            private_verify_model=text("PRIVATE_VERIFY_MODEL", cls.private_verify_model),
            embedding_model=text("EMBEDDING_MODEL", cls.embedding_model),
            reranker_model=text("RERANKER_MODEL", cls.reranker_model),
            chunks=ChunkSettings(strategy="fixed" if strategy == "fixed" else "structure"),
            auth_secret=text("AUTH_SECRET", ""),
            log_level=text("LOG_LEVEL", cls.log_level).upper(),
        )

    @property
    def collection(self) -> str:
        """One per embedding model, because vectors from two models can't be compared."""
        return f"documents-{hashlib.sha256(self.embedding_model.encode()).hexdigest()[:8]}"

    @property
    def index_version(self) -> str:
        """Changes when documents must be processed again although their text is the same."""
        chunks = self.chunks
        return (
            f"1:{self.embedding_model}:{chunks.strategy}:"
            f"{chunks.max_tokens}:{chunks.overlap_tokens}:{chunks.min_tokens}"
        )
