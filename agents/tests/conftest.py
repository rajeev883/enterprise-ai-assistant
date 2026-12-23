"""A scripted model and a fake document search, so no test needs a key or a network."""

import json
import os
import uuid
from collections.abc import AsyncIterator, Sequence
from decimal import Decimal
from typing import Any

import httpx
import psycopg
import pytest

from app.audit import MemoryRecorder
from app.config import Limits
from app.gateway import Reply, parse_reply
from app.memory import Note
from app.run import Run


def says(text: str) -> dict[str, Any]:
    return {"content": text}


def calls(*tools: tuple[str, dict[str, Any] | str]) -> dict[str, Any]:
    """A reply that asks for tools: calls(("rag_search", {"question": "..."}))."""
    return {
        "content": None,
        "tool_calls": [
            {
                "id": f"call_{position}",
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": args if isinstance(args, str) else json.dumps(args),
                },
            }
            for position, (name, args) in enumerate(tools)
        ],
    }


class ScriptedModel:
    """Gives the listed replies in order, and keeps what it was asked."""

    def __init__(self, *replies: dict[str, Any]) -> None:
        self.replies = list(replies)
        self.asked: list[list[dict[str, Any]]] = []

    async def chat(
        self, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]]
    ) -> Reply:
        self.asked.append(list(messages))
        assert self.replies, "the model was asked more often than expected"
        body = {
            "model": "fake",
            "choices": [{"message": self.replies.pop(0), "finish_reason": "stop"}],
            "usage": {"total_tokens": 100},
        }
        return parse_reply(body, Decimal("0.001"))


def passage(id_: str, number: int = 1, text: str = "Hotels cost at most $300.") -> dict[str, Any]:
    return {
        "id": id_,
        "number": number,
        "source": "expenses.md",
        "title": "Expenses",
        "section": "Hotels",
        "page": None,
        "url": None,
        "text": text,
        "link": f"/sources/{id_}",
    }


class FakeSearch:
    """Stands in for the RAG service. `answers` maps a word in the question to a reply."""

    def __init__(self) -> None:
        self.questions: list[str] = []
        self.answers: dict[str, tuple[str, list[dict[str, Any]]]] = {
            "hotel": ("At most $300 a night [1].", [passage("hotel")]),
            "flight": ("Book 21 days ahead [1][2].", [passage("flight"), passage("hotel", 2)]),
        }

    def handle(self, request: httpx.Request) -> httpx.Response:
        question = json.loads(request.content)["question"]
        self.questions.append(question)
        for word, (answer, citations) in self.answers.items():
            if word in question.lower():
                body = {"answer": answer, "found": True, "confidence": "high"}
                return httpx.Response(200, json=body | {"citations": citations})
        body = {"answer": "I could not find this in the documents.", "found": False}
        return httpx.Response(200, json=body | {"confidence": "none", "citations": []})

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handle))


@pytest.fixture
def search() -> FakeSearch:
    return FakeSearch()


def make_run(model: ScriptedModel, request: str = "Hi", **limits: int) -> Run:
    return Run(request, model, MemoryRecorder(), Limits(**limits))


class FakeNotes:
    def __init__(self) -> None:
        self.saved: dict[str, dict[str, str]] = {}

    async def recall(self, user_id: str, text: str) -> list[str]:
        return list(self.saved.get(user_id, {}).values())

    async def add(self, user_id: str, run_id: str, text: str) -> None:
        self.saved.setdefault(user_id, {})[run_id] = text

    async def all(self, user_id: str) -> list[Note]:
        return [Note(id=id_, text=text) for id_, text in self.saved.get(user_id, {}).items()]

    async def delete(self, user_id: str, note_id: str) -> bool:
        return self.saved.get(user_id, {}).pop(note_id, None) is not None


@pytest.fixture
async def database_url() -> AsyncIterator[str]:
    """A temporary database, dropped afterwards."""
    server = os.environ.get("TEST_DATABASE_URL")
    if not server:
        pytest.skip("set TEST_DATABASE_URL to run the end-to-end tests")
    name = f"test_{uuid.uuid4().hex}"
    async with await psycopg.AsyncConnection.connect(server, autocommit=True) as admin:
        await admin.execute(f"CREATE DATABASE {name}")
        yield f"{server.rsplit('/', 1)[0]}/{name}"
        await admin.execute(f"DROP DATABASE {name} WITH (FORCE)")
