"""The Postgres connection pool and schema migrations."""

import logging
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

import asyncpg

from app.config import GatewayConfig

logger = logging.getLogger("gateway")

MIGRATIONS = Path(__file__).resolve().parent.parent / "migrations"
_MIGRATION_LOCK = 7_301_001  # any fixed number, unique to this service

if TYPE_CHECKING:
    Pool = asyncpg.Pool[asyncpg.Record]
else:
    Pool = asyncpg.Pool  # generic only in the type stubs


async def open_pool(settings: Mapping[str, str]) -> Pool:
    # Without DATABASE_URL, asyncpg reads PGHOST, PGUSER, PGPASSWORD, PGDATABASE.
    return await asyncpg.create_pool(
        settings.get("DATABASE_URL") or None, min_size=1, max_size=10, command_timeout=5
    )


async def migrate(pool: Pool) -> None:
    """Run each migrations/*.sql file once, in name order."""
    async with pool.acquire() as connection, connection.transaction():
        # Several gateways may start together. Only one may migrate at a time.
        await connection.execute("SELECT pg_advisory_xact_lock($1)", _MIGRATION_LOCK)
        await connection.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        applied = {
            row["name"] for row in await connection.fetch("SELECT name FROM schema_migrations")
        }
        for path in sorted(MIGRATIONS.glob("*.sql")):
            if path.name not in applied:
                await connection.execute(path.read_text(encoding="utf-8"))
                await connection.execute(
                    "INSERT INTO schema_migrations (name) VALUES ($1)", path.name
                )
                logger.info("applied migration %s", path.name)


async def sync_prices(pool: Pool, config: GatewayConfig) -> None:
    """Copy the prices from models.yaml, where they are edited, into model_prices."""
    await pool.executemany(
        """
        INSERT INTO model_prices (provider, model, input_per_1k_usd, output_per_1k_usd)
        VALUES ($1, $2, $3, $4)
        ON CONFLICT (provider, model) DO UPDATE
        SET input_per_1k_usd = excluded.input_per_1k_usd,
            output_per_1k_usd = excluded.output_per_1k_usd
        """,
        [
            (provider, model, price.input / 1000, price.output / 1000)
            for provider, models in config.prices_per_1m_usd.items()
            for model, price in models.items()
        ],
    )
