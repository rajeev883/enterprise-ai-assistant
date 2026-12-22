"""Load, chunk, embed and index documents, skipping those that haven't changed."""

import asyncio
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from app import db
from app.chunking import ChunkSettings, chunk_document
from app.db import Pool
from app.documents import RawDocument
from app.loaders import UnsupportedFile, load
from app.models import Embedder
from app.retrieval import Retriever
from app.store import KeywordIndex, VectorStore

logger = logging.getLogger("rag")


@dataclass(frozen=True)
class IngestResult:
    source: str
    status: Literal["indexed", "unchanged", "failed"]
    chunks: int = 0
    error: str | None = None


class Ingestor:
    def __init__(
        self,
        pool: Pool,
        store: VectorStore,
        embedder: Embedder,
        retriever: Retriever,
        settings: ChunkSettings,
        index_version: str,
        keyword_path: Path,
    ) -> None:
        self._pool = pool
        self._store = store
        self._embedder = embedder
        self._retriever = retriever
        self._settings = settings
        self._version = index_version
        self._keyword_path = keyword_path
        # Two ingests at once could each save a keyword index without the other's chunks.
        self._lock = asyncio.Lock()

    async def ingest(self, documents: Sequence[RawDocument]) -> list[IngestResult]:
        async with self._lock:
            known = await db.indexed_hashes(
                self._pool, [document.source for document in documents], self._version
            )
            if len(self._retriever.keywords) == 0:
                known = {}  # the index was wiped, so the hashes no longer mean anything
            results: list[IngestResult] = []
            indexed: list[tuple[str, str, str, int]] = []
            for document in documents:
                if known.get(document.source) == document.content_hash:
                    results.append(IngestResult(document.source, "unchanged"))
                    continue
                try:
                    title, count = await asyncio.to_thread(self._index, document)
                except UnsupportedFile as exc:
                    results.append(IngestResult(document.source, "failed", error=str(exc)))
                    continue
                results.append(IngestResult(document.source, "indexed", count))
                indexed.append((document.source, document.content_hash, title, count))
            if indexed:
                self._retriever.keywords = await asyncio.to_thread(self._rebuild_keywords)
                # Last, so a crash before this point means the work is done again.
                await db.record_documents(self._pool, self._version, indexed)
                logger.info("indexed %d documents", len(indexed))
            return results

    def _index(self, raw: RawDocument) -> tuple[str, int]:
        document = load(raw)
        chunks = chunk_document(document, self._settings, self._embedder.count_tokens)
        vectors = self._embedder.embed_passages([chunk.search_text for chunk in chunks])
        self._store.replace(raw.source, chunks, vectors)
        return document.title, len(chunks)

    def _rebuild_keywords(self) -> KeywordIndex:
        index = KeywordIndex.build(self._store.all())
        index.save(self._keyword_path)
        return index


def open_keywords(path: Path, store: VectorStore) -> KeywordIndex:
    """Load the saved index, or rebuild it if it doesn't match the vector store."""
    saved = KeywordIndex.load(path)
    if saved is not None and len(saved) == store.count():
        return saved
    index = KeywordIndex.build(store.all())
    index.save(path)
    return index
