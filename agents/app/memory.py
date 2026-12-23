"""What the assistant remembers between runs: preferences and past requests."""

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol, TypedDict

from chromadb.api import ClientAPI
from pydantic import Field

from app.run import Run
from app.tools.base import Arguments, Tool


class Note(TypedDict):
    id: str
    text: str


Embed = Callable[[Sequence[str]], list[list[float]]]

COLLECTION = "agent-notes"
# Cosine distance. Unrelated texts are at about 0.8 or more with the default model.
_RELATED = 0.6


class Preferences(Protocol):
    async def preferences(self, user_id: str) -> dict[str, str]: ...
    async def set_preference(self, user_id: str, key: str, value: str) -> None: ...


class Notes(Protocol):
    async def recall(self, user_id: str, text: str) -> list[str]: ...
    async def add(self, user_id: str, run_id: str, text: str) -> None: ...
    async def all(self, user_id: str) -> list[Note]: ...
    async def delete(self, user_id: str, note_id: str) -> bool: ...


@dataclass
class MemoryPreferences:
    """For tests and evals."""

    values: dict[str, dict[str, str]] = field(default_factory=dict)

    async def preferences(self, user_id: str) -> dict[str, str]:
        return dict(self.values.get(user_id, {}))

    async def set_preference(self, user_id: str, key: str, value: str) -> None:
        self.values.setdefault(user_id, {})[key] = value


class ChromaNotes:
    """One short note per finished run, found again by meaning."""

    def __init__(self, client: ClientAPI, embed: Embed) -> None:
        self._client = client
        self._embed = embed

    async def recall(self, user_id: str, text: str) -> list[str]:
        def query() -> list[str]:
            found = self._collection().query(
                query_embeddings=self._embed([text]),
                n_results=3,
                where={"user_id": user_id},
                include=["documents", "distances"],
            )
            documents, distances = (found["documents"] or [[]])[0], (found["distances"] or [[]])[0]
            pairs = zip(documents, distances, strict=True)
            return [document for document, distance in pairs if distance < _RELATED]

        return await asyncio.to_thread(query)

    async def add(self, user_id: str, run_id: str, text: str) -> None:
        def upsert() -> None:
            # The run's id as the key, so doing this twice leaves one note.
            self._collection().upsert(
                ids=[run_id],
                documents=[text],
                embeddings=self._embed([text]),
                metadatas=[{"user_id": user_id}],
            )

        await asyncio.to_thread(upsert)

    async def all(self, user_id: str) -> list[Note]:
        def get() -> list[Note]:
            found = self._collection().get(where={"user_id": user_id})
            pairs = zip(found["ids"], found["documents"] or [], strict=True)
            return [Note(id=id_, text=text) for id_, text in pairs]

        return await asyncio.to_thread(get)

    async def delete(self, user_id: str, note_id: str) -> bool:
        """False if this user has no such note."""

        def remove() -> bool:
            collection = self._collection()
            found = collection.get(ids=[note_id], where={"user_id": user_id})["ids"]
            if found:
                collection.delete(ids=found)
            return bool(found)

        return await asyncio.to_thread(remove)

    def _collection(self) -> Any:
        return self._client.get_or_create_collection(
            COLLECTION, embedding_function=None, metadata={"hnsw:space": "cosine"}
        )


def note_for(request: str, outcome: str) -> str:
    return f"{datetime.now(UTC):%Y-%m-%d}: asked: {request[:300]} | result: {outcome[:300]}"


class Preference(Arguments):
    key: str = Field(
        pattern=r"^[a-z][a-z_]{1,39}$", description="What it is about, such as reply_length or tone"
    )
    value: str = Field(min_length=1, max_length=200)


def save_preference(preferences: Preferences) -> Tool[Preference]:
    async def run(arguments: Preference, run: Run) -> dict[str, Any]:
        await preferences.set_preference(run.user_id, arguments.key, arguments.value)
        return {"saved": arguments.key}

    return Tool("save_preference", "Remember a lasting preference", Preference, run)
