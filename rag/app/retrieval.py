"""Find the passages that best match a question: dense + BM25, fused, reranked."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from app import telemetry
from app.documents import Chunk
from app.models import Embedder, Reranker, Vector
from app.store import KeywordIndex

Mode = Literal["dense", "bm25", "hybrid", "hybrid_rerank"]

SEARCH_LIMIT = 20  # from each index
RERANK_LIMIT = 30  # candidates the cross-encoder reads
_RRF_K = 60  # from the paper that introduced RRF; dampens the lead of the first ranks


@dataclass(frozen=True)
class Passage:
    id: str
    chunk: Chunk
    score: float | None = None  # the reranker's score, if it ran


class PassageStore(Protocol):
    """The shared documents in ChromaDB, or one person's PDF in memory."""

    def search(self, vector: Vector, limit: int) -> list[str]: ...
    def get(self, ids: Sequence[str]) -> dict[str, Chunk]: ...


def reciprocal_rank_fusion(rankings: Sequence[Sequence[str]]) -> list[str]:
    """Merge rankings by summing 1 / (k + rank). Uses positions, never raw scores."""
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, id_ in enumerate(ranking, start=1):
            scores[id_] = scores.get(id_, 0.0) + 1 / (_RRF_K + rank)
    return sorted(scores, key=lambda id_: -scores[id_])


class Retriever:
    def __init__(
        self,
        store: PassageStore,
        keywords: KeywordIndex,
        embedder: Embedder,
        reranker: Reranker,
    ) -> None:
        self._store = store
        self.keywords = keywords  # replaced after each ingest
        self._embedder = embedder
        self.reranker = reranker

    def retrieve(self, question: str, limit: int, mode: Mode = "hybrid_rerank") -> list[Passage]:
        """Blocking: runs both local models. Call it from a worker thread."""
        rankings: list[list[str]] = []
        if mode != "bm25":
            with telemetry.stage("embed"):
                vector = self._embedder.embed_query(question)
            with telemetry.stage("dense"):
                rankings.append(self._store.search(vector, SEARCH_LIMIT))
        if mode != "dense":
            with telemetry.stage("bm25"):
                rankings.append(self.keywords.search(question, SEARCH_LIMIT))
        ids = reciprocal_rank_fusion(rankings)

        if mode != "hybrid_rerank":
            chunks = self._store.get(ids[:limit])
            return [Passage(id_, chunks[id_]) for id_ in ids[:limit] if id_ in chunks]

        chunks = self._store.get(ids[:RERANK_LIMIT])
        # A document replaced a moment ago may still be in the keyword index.
        candidates = [id_ for id_ in ids[:RERANK_LIMIT] if id_ in chunks]
        if not candidates:
            return []
        with telemetry.stage("rerank"):
            scores = self.reranker.score(question, [chunks[id_].search_text for id_ in candidates])
        ranked = sorted(zip(candidates, scores, strict=True), key=lambda pair: -pair[1])
        return [Passage(id_, chunks[id_], score) for id_, score in ranked[:limit]]
