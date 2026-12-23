"""Search the company's documents, by asking the RAG service."""

import re
from typing import Any

import httpx
from pydantic import Field

from app import tracing
from app.http import CallFailed, post_patiently
from app.run import Run
from app.tools.base import Arguments, Tool, ToolError

_CITATION = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")


class Search(Arguments):
    question: str = Field(
        min_length=3, max_length=2000, description="One complete question, in plain words"
    )


def rag_search(client: httpx.AsyncClient, url: str, patience: float) -> Tool[Search]:
    async def run(arguments: Search, run: Run) -> dict[str, Any]:
        try:
            response = await post_patiently(
                client,
                "Document search",
                f"{url}/ask",
                {"question": arguments.question},
                patience,
                tracing.headers(),
            )
        except CallFailed as exc:
            raise ToolError(str(exc), "unavailable") from exc
        body = response.json()
        # The service numbers passages per question. Renumber them for the whole run.
        citations = body["citations"]
        numbers = run.cite([_source(citation) for citation in citations])
        renumbered = {c["number"]: n for c, n in zip(citations, numbers, strict=True)}

        def replace(match: re.Match[str]) -> str:
            old = [int(number) for number in match[1].split(",")]
            return "".join(f"[{renumbered[n]}]" for n in old if n in renumbered)

        return {
            "found": body["found"],
            "confidence": body["confidence"],
            "answer": _CITATION.sub(replace, body["answer"]),
        }

    return Tool(
        name="rag_search",
        description=(
            "Ask the company's documents one question. Returns an answer checked against the "
            "documents, with [n] citations. Ask separate questions for separate facts."
        ),
        arguments=Search,
        run=run,
        timeout=patience + 180,  # the service makes two model calls of its own
    )


def _source(citation: dict[str, Any]) -> dict[str, Any]:
    keys = ("id", "source", "title", "section", "page", "url", "text")
    return {key: citation.get(key) for key in keys}
