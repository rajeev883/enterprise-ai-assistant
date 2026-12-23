"""People's own PDFs: kept for a day, and searched by nobody but the person who sent them.

A PDF has at most a few hundred passages. So a question loads that one document from
Postgres and searches it in memory, and the shared indexes never see it.
"""

import asyncio
import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from itertools import groupby
from pathlib import PurePath
from typing import Literal
from uuid import UUID

import asyncpg
import numpy as np
from fastapi import HTTPException

from app.auth import Person
from app.chunking import ChunkSettings, chunk_document
from app.db import Pool
from app.documents import Chunk, Document
from app.models import Embedder, Reranker, Vector
from app.read_pdf import MAX_PAGES, Unreadable, read_pdf
from app.retrieval import Retriever
from app.store import KeywordIndex

logger = logging.getLogger("rag")

Kind = Literal["upload", "question"]

_USE_LOCK = 7_301_102  # one counter at a time, so two requests can't both take the last one
_CLEAN_UP_SECONDS = 600


@dataclass(frozen=True)
class Limits:
    megabytes: int = 5
    pages: int = MAX_PAGES
    passages: int = 300
    hours: int = 24  # until a document is deleted
    files: int = 3  # at the same time
    guest_files: int = 1
    # Per day. Guests share a total of their own, so they can't use up everyone's.
    per_person: dict[Kind, int] = field(default_factory=lambda: {"upload": 5, "question": 10})
    everyone: dict[Kind, int] = field(default_factory=lambda: {"upload": 30, "question": 40})
    all_guests: dict[Kind, int] = field(default_factory=lambda: {"upload": 15, "question": 20})

    def files_of(self, person: Person) -> int:
        return self.guest_files if person.guest else self.files


@dataclass(frozen=True)
class Upload:
    id: UUID
    name: str
    pages: int
    passages: int
    expires_at: datetime


class OneDocument:
    """The passages of one PDF in memory, with the same two calls as the shared store."""

    def __init__(self, chunks: Sequence[Chunk], vectors: np.ndarray) -> None:
        self._ids = [chunk.id for chunk in chunks]
        self.chunks = dict(zip(self._ids, chunks, strict=True))
        self._vectors = vectors

    def search(self, vector: Vector, limit: int) -> list[str]:
        # The embeddings have length 1, so this is the cosine similarity.
        scores = self._vectors @ np.asarray(vector, dtype=np.float32)
        return [self._ids[i] for i in np.argsort(-scores, kind="stable")[:limit]]

    def get(self, ids: Sequence[str]) -> dict[str, Chunk]:
        return {id_: self.chunks[id_] for id_ in ids if id_ in self.chunks}


class Uploads:
    def __init__(
        self,
        pool: Pool,
        embedder: Embedder,
        reranker: Reranker,
        settings: ChunkSettings,
        limits: Limits,
    ) -> None:
        self._pool = pool
        self._embedder = embedder
        self._reranker = reranker
        self._settings = settings
        self.limits = limits
        # One PDF at a time, so uploads can't take all the memory and CPU.
        self._busy = asyncio.Lock()

    async def add(self, person: Person, name: str, content: bytes) -> Upload:
        name = _tidy(name)
        if b"%PDF-" not in content[:1024]:
            raise HTTPException(400, "Only PDF files can be uploaded")
        await self._take(person, "upload")
        async with self._busy:
            try:
                read = await read_pdf(content)
            except Unreadable as exc:
                raise HTTPException(400, f"{exc}.") from exc
            document = Document(name, PurePath(name).stem, read.blocks)
            chunks, vectors = await asyncio.to_thread(self._embed, document)
        async with self._pool.acquire() as connection, connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock($1)", _USE_LOCK)
            await self._check_files(connection, person)  # again, as two can arrive at once
            row = await connection.fetchrow(
                """
                INSERT INTO uploads (owner, name, pages, passages, vectors, expires_at)
                VALUES ($1, $2, $3, $4, $5, now() + make_interval(hours => $6))
                RETURNING id, expires_at
                """,
                person.id,
                name,
                read.pages,
                json.dumps([{"text": chunk.text, "page": chunk.page} for chunk in chunks]),
                vectors.tobytes(),
                self.limits.hours,
            )
        assert row is not None
        return Upload(row["id"], name, read.pages, len(chunks), row["expires_at"])

    def _embed(self, document: Document) -> tuple[list[Chunk], np.ndarray]:
        # Page by page, because a passage over two pages would name only the first.
        chunks: list[Chunk] = []
        for _, blocks in groupby(document.blocks, key=lambda block: block.page):
            page = replace(document, blocks=list(blocks))
            for chunk in chunk_document(page, self._settings, self._embedder.count_tokens):
                chunks.append(replace(chunk, index=len(chunks)))
        if len(chunks) > self.limits.passages:
            raise HTTPException(400, "This PDF has too much text. Try a part of it.")
        vectors = self._embedder.embed_passages([chunk.search_text for chunk in chunks])
        return chunks, np.asarray(vectors, dtype=np.float32)

    async def of(self, person: Person) -> list[Upload]:
        rows = await self._pool.fetch(
            """
            SELECT id, name, pages, jsonb_array_length(passages) AS passages, expires_at
            FROM uploads WHERE owner = $1 AND expires_at > now() ORDER BY created_at DESC
            """,
            person.id,
        )
        return [Upload(**row) for row in rows]

    async def open(self, person: Person, id_: UUID) -> Retriever:
        """A search over this one document. Somebody else's looks like a missing one."""
        row = await self._pool.fetchrow(
            """
            SELECT name, passages, vectors FROM uploads
            WHERE id = $1 AND owner = $2 AND expires_at > now()
            """,
            id_,
            person.id,
        )
        if row is None:
            raise HTTPException(404, "This PDF is no longer here. Please upload it again.")
        return await asyncio.to_thread(self._retriever, row)

    def _retriever(self, row: asyncpg.Record) -> Retriever:
        name = row["name"]
        chunks = [
            Chunk(name, PurePath(name).stem, passage["text"], index, page=passage["page"])
            for index, passage in enumerate(json.loads(row["passages"]))
        ]
        vectors = np.frombuffer(row["vectors"], dtype=np.float32).reshape(len(chunks), -1)
        document = OneDocument(chunks, vectors)
        keywords = KeywordIndex.build(document.chunks)
        return Retriever(document, keywords, self._embedder, self._reranker)

    async def delete(self, person: Person, id_: UUID) -> None:
        await self._pool.execute("DELETE FROM uploads WHERE id = $1 AND owner = $2", id_, person.id)

    # --- limits ---

    async def take_question(self, person: Person) -> None:
        await self._take(person, "question")

    async def give_back_question(self, person: Person) -> None:
        """No answer came, for a reason that isn't the person's fault."""
        await self._pool.execute(
            "UPDATE upload_use SET amount = amount - 1 "
            "WHERE day = (now() AT TIME ZONE 'UTC')::date AND owner = $1 AND kind = 'question' "
            "AND amount > 0",
            person.id,
        )

    async def left_today(self, person: Person, kind: Kind) -> int:
        return max(
            0, min(self._remaining(await self._used(self._pool, person, kind), kind, person))
        )

    async def _take(self, person: Person, kind: Kind) -> None:
        """Count one use, or refuse it."""
        async with self._pool.acquire() as connection, connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock($1)", _USE_LOCK)
            if kind == "upload":
                await self._check_files(connection, person)
            own, shared = self._remaining(await self._used(connection, person, kind), kind, person)
            if own <= 0:
                raise HTTPException(
                    429,
                    f"The daily limit for PDFs is reached: {self.limits.per_person[kind]} "
                    f"{kind}s per person. Please come back tomorrow.",
                )
            if shared <= 0:
                raise HTTPException(
                    429,
                    f"The daily limit for PDFs is reached: all visitors together have used "
                    f"today's {kind}s. Please come back tomorrow.",
                )
            await connection.execute(
                """
                INSERT INTO upload_use (day, owner, kind, guest, amount)
                VALUES ((now() AT TIME ZONE 'UTC')::date, $1, $2, $3, 1)
                ON CONFLICT (day, owner, kind) DO UPDATE SET amount = upload_use.amount + 1
                """,
                person.id,
                kind,
                person.guest,
            )

    async def _check_files(
        self, connection: "asyncpg.pool.PoolConnectionProxy[asyncpg.Record]", person: Person
    ) -> None:
        kept = await connection.fetchval(
            "SELECT count(*) FROM uploads WHERE owner = $1 AND expires_at > now()", person.id
        )
        allowed = self.limits.files_of(person)
        if kept >= allowed:
            files = "1 PDF" if allowed == 1 else f"{allowed} PDFs"
            raise HTTPException(
                409, f"You can have {files} at a time. Delete one before you add another."
            )

    async def _used(
        self,
        connection: "Pool | asyncpg.pool.PoolConnectionProxy[asyncpg.Record]",
        person: Person,
        kind: Kind,
    ) -> asyncpg.Record:
        row = await connection.fetchrow(
            """
            SELECT coalesce(sum(amount) FILTER (WHERE owner = $1), 0)::int AS own,
                   coalesce(sum(amount) FILTER (WHERE guest = $3), 0)::int AS shared
            FROM upload_use WHERE day = (now() AT TIME ZONE 'UTC')::date AND kind = $2
            """,
            person.id,
            kind,
            person.guest,
        )
        assert row is not None
        return row

    def _remaining(self, used: asyncpg.Record, kind: Kind, person: Person) -> tuple[int, int]:
        total = self.limits.all_guests if person.guest else self.limits.everyone
        return self.limits.per_person[kind] - used["own"], total[kind] - used["shared"]

    # --- cleaning up ---

    async def clean_up(self) -> None:
        await self._pool.execute("DELETE FROM uploads WHERE expires_at <= now()")
        await self._pool.execute(
            "DELETE FROM upload_use WHERE day < (now() AT TIME ZONE 'UTC')::date - 1"
        )

    async def clean_up_regularly(self) -> None:
        while True:
            try:
                await self.clean_up()
            except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError) as exc:
                logger.error("could not delete expired uploads: %s", type(exc).__name__)
            await asyncio.sleep(_CLEAN_UP_SECONDS)


def _tidy(name: str) -> str:
    """The last part of the name, without control characters, and not endless."""
    name = re.sub(r"[\x00-\x1f\x7f]", "", re.split(r"[\\/]", name)[-1])
    name = name.encode("utf-8", "ignore").decode("utf-8").strip()
    stem = re.sub(r"\.pdf$", "", name, flags=re.IGNORECASE).strip()[:100]
    return f"{stem or 'document'}.pdf"
