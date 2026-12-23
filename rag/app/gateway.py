"""Calls the LLM gateway. This service never talks to a model provider directly."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx

from app import tracing


class GatewayError(Exception):
    def __init__(self, message: str, status: int = 502, retry_after: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


class Gateway:
    def __init__(self, client: httpx.AsyncClient, url: str, api_key: str) -> None:
        self._client = client
        self._url = url
        self._api_key = api_key

    async def complete(self, model: str, system: str, user: str, max_tokens: int) -> str:
        async with self._post(model, system, user, max_tokens) as response:
            await response.aread()
            choice = response.json()["choices"][0]
        text = (choice["message"]["content"] or "").strip()
        _check(text, choice["finish_reason"], max_tokens)
        return text

    async def stream(
        self, model: str, system: str, user: str, max_tokens: int
    ) -> AsyncIterator[str]:
        """The same, but piece by piece. A failure can come after some of the text."""
        text, finish_reason = "", None
        async with self._post(model, system, user, max_tokens, stream=True) as response:
            async for line in response.aiter_lines():
                if not line.startswith("data: ") or line == "data: [DONE]":
                    continue
                event = json.loads(line.removeprefix("data: "))
                if "error" in event:
                    raise GatewayError(f"LLM gateway: {event['error']['message']}")
                for choice in event["choices"]:
                    finish_reason = choice["finish_reason"] or finish_reason
                    if piece := choice["delta"].get("content"):
                        text += piece
                        yield piece
        if finish_reason is None:
            raise GatewayError("The model's answer was cut off")
        _check(text.strip(), finish_reason, max_tokens)

    @asynccontextmanager
    async def _post(
        self, model: str, system: str, user: str, max_tokens: int, stream: bool = False
    ) -> AsyncIterator[httpx.Response]:
        if not self._api_key:
            raise GatewayError("Set GATEWAY_API_KEY in .env to a gateway team's key", status=503)
        body: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0,
            "max_tokens": max_tokens,
            "stream": stream,
        }
        headers = {"authorization": f"Bearer {self._api_key}"} | tracing.headers()
        url = f"{self._url}/chat/completions"
        try:
            async with self._client.stream("POST", url, headers=headers, json=body) as response:
                if response.status_code != 200:
                    await response.aread()
                    raise _error(response)
                yield response
        except httpx.TimeoutException as exc:
            raise GatewayError("The LLM gateway took too long to answer", status=504) from exc
        except httpx.HTTPError as exc:
            raise GatewayError("The LLM gateway can't be reached") from exc


def _check(text: str, finish_reason: str, max_tokens: int) -> None:
    if finish_reason == "length":
        # Half an answer could read as a complete one and say the opposite.
        raise GatewayError(f"The model's answer passed its limit of {max_tokens} tokens")
    if not text:
        raise GatewayError("The model returned an empty answer")


def _error(response: httpx.Response) -> GatewayError:
    try:
        message = str(response.json()["error"]["message"])
    except (ValueError, KeyError, TypeError):
        message = f"HTTP {response.status_code}"
    if response.status_code == 401:
        return GatewayError("The gateway refused GATEWAY_API_KEY", status=503)
    # Budget and rate limits are passed on, so the caller knows to wait or stop.
    status = response.status_code if response.status_code in (402, 429) else 502
    return GatewayError(f"LLM gateway: {message}", status, response.headers.get("retry-after"))


async def complete_patiently(
    gateway: Gateway, model: str, system: str, user: str, max_tokens: int, attempts: int = 6
) -> str:
    """For batch jobs such as the eval: wait out rate limits instead of failing."""
    for attempt in range(1, attempts + 1):
        try:
            return await gateway.complete(model, system, user, max_tokens)
        except GatewayError as exc:
            if exc.status not in (429, 502, 504) or attempt == attempts:
                raise
            try:
                wait = float(exc.retry_after or "")
            except ValueError:
                wait = 5 * 2 ** (attempt - 1)
            await asyncio.sleep(min(wait, 90) + 0.5)
    raise AssertionError("unreachable")
