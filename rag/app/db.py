"""Postgres: which documents are indexed, and past eval results."""

import json
import logging
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import asyncpg

logger = logging.getLogger("rag")

MIGRATIONS = Path(__file__).resolve().parent.parent / "migrations"
_MIGRATION_LOCK = 7_301_002  # the gateway uses 7_301_001

if TYPE_CHECKING:
    Pool = asyncpg.Pool[asyncpg.Record]
else:
    Pool = asyncpg.Pool  # generic only in the type stubs


async def open_pool(database_url: str | None) -> Pool:
    # Without a URL, asyncpg reads PGHOST, PGUSER, PGPASSWORD, PGDATABASE.
    return await asyncpg.create_pool(database_url, min_size=1, max_size=5, command_timeout=10)


async def migrate(pool: Pool) -> None:
    """Run each migrations/*.sql file once, in name order."""
    async with pool.acquire() as connection, connection.transaction():
        await connection.execute("SELECT pg_advisory_xact_lock($1)", _MIGRATION_LOCK)
        # Its own table, because the gateway shares this database and has a
        # schema_migrations table with its own file names in it.
        await connection.execute(
            "CREATE TABLE IF NOT EXISTS rag_schema_migrations "
            "(name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        rows = await connection.fetch("SELECT name FROM rag_schema_migrations")
        applied = {row["name"] for row in rows}
        for path in sorted(MIGRATIONS.glob("*.sql")):
            if path.name not in applied:
                await connection.execute(path.read_text(encoding="utf-8"))
                await connection.execute(
                    "INSERT INTO rag_schema_migrations (name) VALUES ($1)", path.name
                )
                logger.info("applied migration %s", path.name)


async def indexed_hashes(pool: Pool, sources: Sequence[str], index_version: str) -> dict[str, str]:
    rows = await pool.fetch(
        "SELECT source, content_hash FROM documents WHERE source = ANY($1) AND index_version = $2",
        list(sources),
        index_version,
    )
    return {row["source"]: row["content_hash"] for row in rows}


async def record_documents(
    pool: Pool, index_version: str, documents: Sequence[tuple[str, str, str, int]]
) -> None:
    """Save (source, content hash, title, chunk count) for each document."""
    await pool.executemany(
        """
        INSERT INTO documents (source, content_hash, title, chunk_count, index_version)
        VALUES ($1, $2, $3, $4, $5)
        ON CONFLICT (source) DO UPDATE
        SET content_hash = excluded.content_hash, title = excluded.title,
            chunk_count = excluded.chunk_count, index_version = excluded.index_version,
            ingested_at = now()
        """,
        [(*document, index_version) for document in documents],
    )


async def save_eval(
    pool: Pool, kind: str, config: Mapping[str, Any], metrics: Mapping[str, Any]
) -> None:
    await pool.execute(
        "INSERT INTO eval_runs (kind, config, metrics) VALUES ($1, $2, $3)",
        kind,
        json.dumps(config),
        json.dumps(metrics),
    )
