"""Postgres: runs, their audit trail, approvals, preferences and the mock office."""

import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Json, Jsonb
from psycopg_pool import AsyncConnectionPool

from app.audit import Step

logger = logging.getLogger("agents")

MIGRATIONS = Path(__file__).resolve().parent.parent / "migrations"
_MIGRATION_LOCK = 7_301_003  # the gateway uses 7_301_001 and the RAG service 7_301_002
_USER_LOCK = 7_301_103  # taken with the user, while their runs are counted

Row = dict[str, Any]
Pool = AsyncConnectionPool[AsyncConnection[DictRow]]


@asynccontextmanager
async def open_pool(database_url: str | None) -> AsyncIterator[Pool]:
    # Without a URL, PGHOST, PGUSER, PGPASSWORD and PGDATABASE are used.
    # autocommit, dict rows and no prepared statements are what LangGraph's saver needs.
    pool: Pool = AsyncConnectionPool(
        database_url or "",
        min_size=1,
        max_size=5,
        open=False,
        kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": 0},
    )
    async with pool:
        await pool.wait(timeout=15)
        yield pool


async def migrate(pool: Pool) -> None:
    """Run each migrations/*.sql file once, in name order."""
    async with pool.connection() as connection, connection.transaction():
        await connection.execute("SELECT pg_advisory_xact_lock(%s)", (_MIGRATION_LOCK,))
        await connection.execute(
            "CREATE TABLE IF NOT EXISTS agents_schema_migrations "
            "(name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        cursor = await connection.execute("SELECT name FROM agents_schema_migrations")
        applied = {row["name"] for row in await cursor.fetchall()}
        for path in sorted(MIGRATIONS.glob("*.sql")):
            if path.name not in applied:
                # Only an unprepared query may hold several statements.
                await connection.execute(path.read_bytes(), prepare=False)
                await connection.execute(
                    "INSERT INTO agents_schema_migrations (name) VALUES (%s)", (path.name,)
                )
                logger.info("applied migration %s", path.name)


@dataclass(frozen=True)
class RunFigures:
    seconds: float  # without the time spent waiting for a person
    steps: int


class TooManyRuns(Exception):
    """The message is for the person."""


class Store:
    def __init__(self, pool: Pool) -> None:
        self._pool = pool

    async def _all(self, sql: str, *values: Any) -> list[Row]:
        async with self._pool.connection() as connection:
            cursor = await connection.execute(sql.encode(), values)
            return await cursor.fetchall() if cursor.description else []

    async def _one(self, sql: str, *values: Any) -> Row | None:
        rows = await self._all(sql, *values)
        return rows[0] if rows else None

    # --- runs ---

    async def create_run(self, user_id: str, request: str, trace_parent: str | None = None) -> UUID:
        row = await self._one(
            "INSERT INTO runs (user_id, input, trace_parent) VALUES (%s, %s, %s) RETURNING id",
            user_id,
            request,
            trace_parent,
        )
        assert row is not None
        run_id: UUID = row["id"]
        return run_id

    async def create_run_within(
        self, user_id: str, request: str, trace_parent: str | None, per_day: int, at_once: int
    ) -> UUID:
        """The same for one person's share. Raises TooManyRuns if it is used up. The lock
        keeps two requests from both taking the last place."""
        async with self._pool.connection() as connection, connection.transaction():
            await connection.execute(
                "SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (_USER_LOCK, user_id)
            )
            cursor = await connection.execute(
                "SELECT count(*) FILTER (WHERE created_at > now() - interval '1 day') AS today, "
                "count(*) FILTER (WHERE status IN ('queued', 'running')) AS open "
                "FROM runs WHERE user_id = %s",
                (user_id,),
            )
            used = await cursor.fetchone()
            assert used is not None
            if per_day and used["today"] >= per_day:
                raise TooManyRuns(
                    f"The daily limit for tasks is reached: {per_day} per person in 24 hours. "
                    "Please come back later."
                )
            if at_once and used["open"] >= at_once:
                raise TooManyRuns(
                    f"The limit for tasks is reached: {at_once} of yours are still being worked "
                    "on. Please wait until one is done."
                )
            cursor = await connection.execute(
                "INSERT INTO runs (user_id, input, trace_parent) VALUES (%s, %s, %s) RETURNING id",
                (user_id, request, trace_parent),
            )
            row = await cursor.fetchone()
        assert row is not None
        run_id: UUID = row["id"]
        return run_id

    async def run(self, run_id: UUID) -> Row | None:
        return await self._one("SELECT * FROM runs WHERE id = %s", run_id)

    async def recent_runs(self, user_id: str, limit: int) -> list[Row]:
        return await self._all(
            "SELECT id, status, input, created_at FROM runs WHERE user_id = %s "
            "ORDER BY created_at DESC LIMIT %s",
            user_id,
            limit,
        )

    async def set_status(
        self, run_id: UUID, status: str, output: Row | None = None, error: str | None = None
    ) -> None:
        await self._all(
            "UPDATE runs SET status = %s, output = coalesce(%s, output), error = %s, "
            "updated_at = now() WHERE id = %s",
            status,
            Jsonb(output) if output is not None else None,
            error,
            run_id,
        )

    async def add_step(self, run_id: UUID, step: Step) -> None:
        """Save the step and add it to the run's totals, together or not at all."""
        async with self._pool.connection() as connection, connection.transaction():
            await connection.execute(
                "INSERT INTO run_steps (run_id, agent, step_type, payload_json, tokens, cost_usd) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (run_id, step.agent, step.type, Json(step.payload), step.tokens, step.cost_usd),
            )
            await connection.execute(
                "UPDATE runs SET tokens = tokens + %s, cost_usd = cost_usd + %s, "
                "tool_calls = tool_calls + %s, updated_at = now() WHERE id = %s",
                (step.tokens, step.cost_usd, int(step.type == "tool"), run_id),
            )

    async def figures(self, run_id: UUID) -> RunFigures:
        row = await self._one(
            "SELECT count(s.id) AS steps, extract(epoch FROM now() - r.created_at - ("
            "  SELECT coalesce(sum(decided_at - created_at), interval '0') FROM approvals"
            "  WHERE run_id = r.id AND decided_at IS NOT NULL"
            "))::float8 AS seconds "
            "FROM runs r LEFT JOIN run_steps s ON s.run_id = r.id WHERE r.id = %s GROUP BY r.id",
            run_id,
        )
        assert row is not None
        return RunFigures(**row)

    async def unfinished(self) -> list[UUID]:
        """Runs that a worker should be working on, whether or not the queue knows."""
        rows = await self._all(
            "SELECT id FROM runs r WHERE status IN ('queued', 'running') OR (status = 'waiting' "
            "AND NOT EXISTS (SELECT 1 FROM approvals a WHERE a.run_id = r.id "
            "AND a.status = 'pending')) ORDER BY created_at"
        )
        return [row["id"] for row in rows]

    async def steps(self, run_id: UUID) -> list[Row]:
        return await self._all("SELECT * FROM run_steps WHERE run_id = %s ORDER BY id", run_id)

    @asynccontextmanager
    async def only_worker(self, run_id: UUID) -> AsyncIterator[None]:
        """Hold a lock, so two workers never advance the same run at once."""
        async with self._pool.connection() as connection:
            await connection.execute("SELECT pg_advisory_lock(hashtext(%s))", (str(run_id),))
            try:
                yield
            finally:
                await connection.execute("SELECT pg_advisory_unlock(hashtext(%s))", (str(run_id),))

    # --- approvals ---

    async def request_approval(
        self, run_id: UUID, interrupt_id: str, action: str, args: Row, reason: str
    ) -> bool:
        """False if this pause already has its approval."""
        row = await self._one(
            "INSERT INTO approvals (run_id, interrupt_id, action, args_json, reason) "
            "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (run_id, interrupt_id) DO NOTHING "
            "RETURNING id",
            run_id,
            interrupt_id,
            action,
            Jsonb(args),
            reason,
        )
        return row is not None

    async def pending_approvals(self, user_id: str) -> list[Row]:
        return await self._all(
            "SELECT a.*, r.input FROM approvals a JOIN runs r ON r.id = a.run_id "
            "WHERE a.status = 'pending' AND r.user_id = %s ORDER BY a.created_at",
            user_id,
        )

    async def approval(self, approval_id: UUID, user_id: str) -> Row | None:
        return await self._one(
            "SELECT a.* FROM approvals a JOIN runs r ON r.id = a.run_id "
            "WHERE a.id = %s AND r.user_id = %s",
            approval_id,
            user_id,
        )

    async def approval_for(self, run_id: UUID, interrupt_id: str) -> Row | None:
        return await self._one(
            "SELECT * FROM approvals WHERE run_id = %s AND interrupt_id = %s", run_id, interrupt_id
        )

    async def decide(
        self, approval_id: UUID, status: str, args: Row, note: str, decided_by: str
    ) -> bool:
        """False if somebody decided first. The WHERE makes that check atomic."""
        row = await self._one(
            "UPDATE approvals SET status = %s, args_json = %s, note = %s, decided_by = %s, "
            "decided_at = now() WHERE id = %s AND status = 'pending' RETURNING id",
            status,
            Jsonb(args),
            note,
            decided_by,
            approval_id,
        )
        return row is not None

    async def claim(self, approval_id: str) -> bool:
        row = await self._one(
            "UPDATE approvals SET started_at = now() WHERE id = %s AND started_at IS NULL "
            "AND status IN ('approved', 'edited') RETURNING id",
            approval_id,
        )
        return row is not None

    # --- preferences ---

    async def preferences(self, user_id: str) -> dict[str, str]:
        rows = await self._all(
            "SELECT key, value FROM user_memory WHERE user_id = %s ORDER BY key", user_id
        )
        return {row["key"]: row["value"] for row in rows}

    async def set_preference(self, user_id: str, key: str, value: str) -> None:
        await self._all(
            "INSERT INTO user_memory (user_id, key, value) VALUES (%s, %s, %s) "
            "ON CONFLICT (user_id, key) DO UPDATE SET value = excluded.value, updated_at = now()",
            user_id,
            key,
            value,
        )

    async def delete_preference(self, user_id: str, key: str) -> bool:
        row = await self._one(
            "DELETE FROM user_memory WHERE user_id = %s AND key = %s RETURNING key", user_id, key
        )
        return row is not None

    # --- mock email and help desk ---

    async def send_email(self, to: str, subject: str, body: str) -> str:
        row = await self._one(
            "INSERT INTO outbox (recipient, subject, body) VALUES (%s, %s, %s) RETURNING id",
            to,
            subject,
            body,
        )
        assert row is not None
        return f"email-{row['id']}"

    async def get_ticket(self, ticket_id: int) -> Row | None:
        return await self._one(
            "SELECT id, title, description, requester, status, priority FROM tickets WHERE id = %s",
            ticket_id,
        )

    async def create_ticket(
        self, title: str, description: str, requester: str, priority: str
    ) -> int:
        row = await self._one(
            "INSERT INTO tickets (title, description, requester, priority) "
            "VALUES (%s, %s, %s, %s) RETURNING id",
            title,
            description,
            requester,
            priority,
        )
        assert row is not None
        return int(row["id"])

    async def update_ticket(self, ticket_id: int, field: str, value: str) -> bool:
        columns: Sequence[str] = ("status", "priority")
        if field not in columns:
            raise ValueError(field)
        row = await self._one(
            f"UPDATE tickets SET {field} = %s WHERE id = %s RETURNING id", value, ticket_id
        )
        return row is not None


class StoreRecorder:
    def __init__(self, store: Store, run_id: UUID) -> None:
        self._store = store
        self._run_id = run_id

    async def add(self, step: Step) -> None:
        await self._store.add_step(self._run_id, step)
