"""Calls the LLM gateway. The agents never talk to a model provider directly."""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol

import httpx

from app.http import CallFailed, post_patiently

ChatMessage = dict[str, Any]  # one message in OpenAI's format


class GatewayError(Exception):
    pass


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str  # JSON as the model wrote it, so it may be broken


@dataclass(frozen=True)
class Reply:
    text: str
    tool_calls: tuple[ToolCall, ...]
    message: ChatMessage  # as it goes back into the conversation
    model: str = ""
    tokens: int = 0
    cost_usd: Decimal = Decimal(0)


class Model(Protocol):
    async def chat(
        self, messages: Sequence[ChatMessage], tools: Sequence[dict[str, Any]]
    ) -> Reply: ...


class Gateway:
    def __init__(
        self, client: httpx.AsyncClient, url: str, api_key: str, alias: str, patience: float
    ) -> None:
        self._client = client
        self._url = url
        self._api_key = api_key
        self._alias = alias
        self._patience = patience

    async def chat(self, messages: Sequence[ChatMessage], tools: Sequence[dict[str, Any]]) -> Reply:
        if not self._api_key:
            raise GatewayError("Set GATEWAY_API_KEY in .env to a gateway team's key")
        # Thinking tokens count towards max_tokens on some models, so leave room.
        body: dict[str, Any] = {
            "model": self._alias,
            "messages": list(messages),
            "temperature": 0,
            "max_tokens": 4000,
        }
        if tools:
            body["tools"] = list(tools)
        try:
            response = await post_patiently(
                self._client,
                "LLM gateway",
                f"{self._url}/chat/completions",
                body,
                self._patience,
                {"authorization": f"Bearer {self._api_key}"},
            )
        except CallFailed as exc:
            raise GatewayError(str(exc)) from exc
        return parse_reply(
            response.json(), Decimal(response.headers.get("x-gateway-cost-usd") or 0)
        )


def parse_reply(body: dict[str, Any], cost_usd: Decimal = Decimal(0)) -> Reply:
    try:
        choice = body["choices"][0]
        message = choice["message"]
        text = (message.get("content") or "").strip()
        raw_calls = message.get("tool_calls") or []
        calls = tuple(
            ToolCall(c["id"], c["function"]["name"], c["function"]["arguments"]) for c in raw_calls
        )
        tokens = int((body.get("usage") or {}).get("total_tokens") or 0)
    except (KeyError, IndexError, TypeError) as exc:
        raise GatewayError("The LLM gateway sent an answer that can't be read") from exc
    if choice.get("finish_reason") == "length":
        # Half an email, or half a tool call, must not be acted on.
        raise GatewayError("The model's answer was cut off because it was too long")
    if not text and not calls:
        raise GatewayError("The model returned an empty answer")
    back: ChatMessage = {"role": "assistant", "content": text or None}
    if raw_calls:
        # Sent back whole, because Gemini's calls carry a signature it checks.
        back["tool_calls"] = [_repaired(call) for call in raw_calls]
    return Reply(text, calls, back, str(body.get("model") or ""), tokens, cost_usd)


def _repaired(call: dict[str, Any]) -> dict[str, Any]:
    """The gateway refuses a conversation with broken JSON in it. The model is told
    about its mistake in the tool's result instead."""
    if parse_object(call["function"]["arguments"]) is not None:
        return call
    return call | {"function": call["function"] | {"arguments": "{}"}}


def parse_object(text: str) -> dict[str, Any] | None:
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None
