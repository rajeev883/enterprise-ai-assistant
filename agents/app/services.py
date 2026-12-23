"""Puts a run together from the settings: tools, memory, model and checkpoints."""

import asyncio
import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import lru_cache
from typing import Any
from uuid import UUID

import chromadb
import httpx
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.types import Command

from app.config import Settings
from app.gateway import Gateway, GatewayError, Model
from app.graph import Context, Team, build_graph
from app.memory import ChromaNotes, Note, Notes, Preferences
from app.office import Office
from app.run import LimitReached, Run
from app.store import Pool, Store, StoreRecorder, migrate, open_pool
from app.tools.base import Tool
from app.tools.office import create_ticket, send_email, ticket_lookup, update_record
from app.tools.rag_search import rag_search

logger = logging.getLogger("agents")

FINISHED = frozenset({"completed", "rejected", "stopped"})


@dataclass(frozen=True)
class Overrides:
    """What tests replace. Production leaves these empty."""

    model: Model | None = None
    notes: Notes | None = None
    transport: httpx.AsyncBaseTransport | None = None  # stands in for the RAG service


def actions(office: Office, settings: Settings) -> list[Tool[Any]]:
    return [
        send_email(office, settings.allowed_recipients),
        create_ticket(office),
        update_record(office),
    ]


def build_team(
    client: httpx.AsyncClient,
    settings: Settings,
    office: Office,
    preferences: Preferences,
    notes: Notes,
) -> Team:
    search = rag_search(client, settings.rag_url, settings.patience_seconds)
    return Team(
        research=[search, ticket_lookup(office)],
        actions=actions(office, settings),
        preferences=preferences,
        notes=notes,
    )


@asynccontextmanager
async def open_store(settings: Settings) -> AsyncIterator[tuple[Pool, Store]]:
    async with open_pool(settings.database_url) as pool:
        await migrate(pool)
        await AsyncPostgresSaver(pool).setup()
        yield pool, Store(pool)


async def advance(run_id: UUID, settings: Settings, overrides: Overrides | None = None) -> str:
    """Take a run as far as it can go: to its end, or to the next approval.

    The same call starts a run, resumes it after a decision and picks it up after a
    crash. Which one it is follows from the last checkpoint, so calling it once too
    often is harmless. Returns the run's status.
    """
    given = overrides or Overrides()
    async with (
        open_store(settings) as (pool, store),
        httpx.AsyncClient(
            timeout=httpx.Timeout(settings.timeout_seconds, connect=5), transport=given.transport
        ) as client,
        store.only_worker(run_id),
    ):
        row = await store.run(run_id)
        if row is None or row["status"] in FINISHED:
            return row["status"] if row else "unknown"
        notes = given.notes or await asyncio.to_thread(open_notes, settings)
        team = build_team(client, settings, store, store, notes)
        run = Run(
            request=row["input"],
            model=given.model
            or Gateway(
                client,
                settings.gateway_url,
                settings.gateway_api_key,
                settings.agent_model,
                settings.patience_seconds,
            ),
            recorder=StoreRecorder(store, run_id),
            limits=settings.limits,
            user_id=row["user_id"],
            id=str(run_id),
            tokens=row["tokens"],
            tool_calls=row["tool_calls"],
            claim=store.claim,
        )
        graph = build_graph(AsyncPostgresSaver(pool))
        config: Any = {"configurable": {"thread_id": str(run_id)}, "recursion_limit": 100}
        context = Context(run, team)

        saved = await graph.aget_state(config)
        finished = saved.created_at is not None and not saved.next
        work: Any = None  # carry on from the last checkpoint
        if saved.created_at is None:
            work = {"turns": 0}
        elif saved.interrupts:
            approval = await store.approval_for(run_id, saved.interrupts[0].id)
            if approval is not None:
                if approval["status"] == "pending":
                    return "waiting"
                work = Command(
                    resume={
                        "approval_id": str(approval["id"]),
                        "status": approval["status"],
                        "args": approval["args_json"],
                        "note": approval["note"],
                        "by": approval["decided_by"],
                    }
                )
        elif not finished:
            # The replay needs to know that this node's first try didn't count.
            await run.record("system", "decision", {"restarted": saved.next[0]})

        await store.set_status(run_id, "running")
        try:
            if not finished:  # else the worker died just before it saved the result
                await graph.ainvoke(work, config, context=context)
        except LimitReached as exc:
            await run.record("system", "error", {"message": str(exc)})
            await store.set_status(run_id, "stopped", error=str(exc))
            return "stopped"
        except GatewayError as exc:
            await run.record("system", "error", {"message": str(exc)})
            await store.set_status(run_id, "failed", error=str(exc))
            return "failed"
        except Exception:  # a bug: don't leave the run looking busy forever
            await store.set_status(run_id, "failed", error="Something went wrong inside the run")
            raise

        saved = await graph.aget_state(config)
        if saved.interrupts:
            pending = saved.interrupts[0]
            await store.set_status(run_id, "waiting")
            await store.request_approval(
                run_id,
                pending.id,
                pending.value["action"],
                pending.value["args"],
                pending.value["reason"],
            )
            return "waiting"
        output = saved.values["output"]
        status = "rejected" if "rejected" in output else "completed"
        await store.set_status(run_id, status, output)
        return status


@lru_cache(maxsize=1)
def _embedder() -> Any:
    """A small model that Chroma ships. It is loaded once per process and needs no
    PyTorch, so the worker stays small."""
    from chromadb.utils.embedding_functions import ONNXMiniLM_L6_V2

    return ONNXMiniLM_L6_V2(preferred_providers=["CPUExecutionProvider"])


def embed(texts: Sequence[str]) -> list[list[float]]:
    return [[float(number) for number in vector] for vector in _embedder()(list(texts))]


def open_notes(settings: Settings) -> Notes:
    try:
        client = chromadb.HttpClient(settings.chroma_host, settings.chroma_port)
        return ChromaNotes(client, embed)
    except Exception as exc:  # Chroma raises several kinds when it can't connect
        logger.warning("running without notes, ChromaDB can't be reached: %s", exc)
        return NoNotes()


class NoNotes:
    async def recall(self, user_id: str, text: str) -> list[str]:
        return []

    async def add(self, user_id: str, run_id: str, text: str) -> None:
        return None

    async def all(self, user_id: str) -> list[Note]:
        return []

    async def delete(self, user_id: str, note_id: str) -> bool:
        return False
