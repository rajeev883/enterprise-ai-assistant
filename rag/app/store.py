"""The two search indexes: ChromaDB for meaning, BM25 for exact words."""

import json
import os
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from chromadb.api import ClientAPI
from chromadb.api.models.Collection import Collection
from rank_bm25 import BM25Okapi

from app.documents import Chunk
from app.models import Vector

_BATCH = 500
_SEPARATOR = "\x1f"  # joins a chunk's section headings into one metadata string


class VectorStore:
    """Chunks and their embeddings in ChromaDB. Holds the only full copy of the text."""

    def __init__(self, client: ClientAPI, collection: str) -> None:
        self._collection: Collection = client.get_or_create_collection(
            collection,
            configuration={"hnsw": {"space": "cosine"}},
            embedding_function=None,  # vectors are always computed by this service
        )

    def replace(self, source: str, chunks: Sequence[Chunk], vectors: Sequence[Vector]) -> None:
        """Store a document's chunks and drop those left from an older version."""
        for start in range(0, len(chunks), _BATCH):
            batch = chunks[start : start + _BATCH]
            self._collection.upsert(
                ids=[chunk.id for chunk in batch],
                embeddings=list(vectors[start : start + _BATCH]),
                documents=[chunk.text for chunk in batch],
                metadatas=[_to_metadata(chunk) for chunk in batch],
            )
        stored = self._collection.get(where={"source": source}, include=[])["ids"]
        if stale := sorted(set(stored) - {chunk.id for chunk in chunks}):
            self._collection.delete(ids=stale)

    def count(self) -> int:
        return self._collection.count()

    def search(self, vector: Vector, limit: int) -> list[str]:
        found = self._collection.query(query_embeddings=[vector], n_results=limit, include=[])
        return found["ids"][0]

    def get(self, ids: Sequence[str]) -> dict[str, Chunk]:
        if not ids:
            return {}
        return self._read(self._collection.get(ids=list(ids), include=["documents", "metadatas"]))

    def all(self) -> dict[str, Chunk]:
        chunks: dict[str, Chunk] = {}
        while True:
            page = self._read(
                self._collection.get(
                    limit=_BATCH, offset=len(chunks), include=["documents", "metadatas"]
                )
            )
            chunks |= page
            if len(page) < _BATCH:
                return chunks

    @staticmethod
    def _read(found: Mapping[str, Any]) -> dict[str, Chunk]:
        rows = zip(found["ids"], found["documents"], found["metadatas"], strict=True)
        return {id_: _from_metadata(text, metadata) for id_, text, metadata in rows}


def _to_metadata(chunk: Chunk) -> dict[str, str | int]:
    values: dict[str, str | int | None] = {
        "source": chunk.source,
        "title": chunk.title,
        "index": chunk.index,
        "section": _SEPARATOR.join(chunk.section),
        "page": chunk.page,
        "url": chunk.url,
        "last_updated": chunk.last_updated,
    }
    return {key: value for key, value in values.items() if value is not None}


def _from_metadata(text: str, metadata: Mapping[str, Any]) -> Chunk:
    section = metadata["section"]
    return Chunk(
        source=metadata["source"],
        title=metadata["title"],
        text=text,
        index=metadata["index"],
        section=tuple(section.split(_SEPARATOR)) if section else (),
        page=metadata.get("page"),
        url=metadata.get("url"),
        last_updated=metadata.get("last_updated"),
    )


_WORD = re.compile(r"\w+(?:[.'’-]\w+)*")
_STOP_WORDS = frozenset(
    "a an and are as at be by can did do does for from had has have how i if in is it its me my "
    "of on or our should so than that the their there they this to was we were what when where "
    "which who will with would you your".split()
)


def tokenize(text: str) -> list[str]:
    """Lowercase words without common ones. Compound words also count as their parts."""
    tokens: list[str] = []
    for match in _WORD.finditer(text.lower().replace("’", "'")):
        word = match[0].removesuffix("'s")
        parts = re.split(r"[.'-]", word)
        for token in [word, *parts] if len(parts) > 1 else [word]:
            if token and token not in _STOP_WORDS:
                tokens.append(_stem(token))
    return tokens


def _stem(word: str) -> str:
    """Join singular and plural. A full stemmer would also join "policy" and "police"."""
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


class KeywordIndex:
    """BM25 over the same chunks. Never changed in place: each ingest builds a new one."""

    def __init__(self, ids: list[str], tokens: list[list[str]]) -> None:
        self._ids = ids
        self._tokens = tokens
        self._bm25 = BM25Okapi(tokens) if any(tokens) else None

    def __len__(self) -> int:
        return len(self._ids)

    @classmethod
    def build(cls, chunks: Mapping[str, Chunk]) -> "KeywordIndex":
        return cls(list(chunks), [tokenize(chunk.search_text) for chunk in chunks.values()])

    def search(self, question: str, limit: int) -> list[str]:
        words = set(tokenize(question))
        if self._bm25 is None or not words:
            return []
        scores = self._bm25.get_scores(sorted(words))
        best = sorted(range(len(self._ids)), key=lambda i: -scores[i])[:limit]
        return [self._ids[i] for i in best if not words.isdisjoint(self._tokens[i])]

    def save(self, path: Path) -> None:
        # JSON rather than pickle, because loading a pickle can run code.
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"ids": self._ids, "tokens": self._tokens}), "utf-8")
        os.replace(temporary, path)  # a crash leaves the old file, never half of one

    @classmethod
    def load(cls, path: Path) -> "KeywordIndex | None":
        if not path.exists():
            return None
        saved = json.loads(path.read_text("utf-8"))
        return cls(saved["ids"], saved["tokens"])
