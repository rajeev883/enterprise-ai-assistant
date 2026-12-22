"""POST to another service of this system, waiting out rate limits."""

import asyncio
import logging
from typing import Any

import httpx

logger = logging.getLogger("agents")

# Slow down, or something behind the service failed. Both can pass.
_WORTH_WAITING = frozenset({429, 502, 503, 504})


class CallFailed(Exception):
    pass


async def post_patiently(
    client: httpx.AsyncClient,
    service: str,
    url: str,
    body: dict[str, Any],
    patience: float,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    """A free plan allows about 10 model calls a minute, and a run that gave up there
    would lose all the work it has done. `patience` caps the total wait in seconds."""
    waited, pause = 0.0, 5.0
    while True:
        delay = pause
        try:
            response = await client.post(url, json=body, headers=headers)
        except httpx.TimeoutException as exc:
            raise CallFailed(f"{service} took too long to answer") from exc
        except httpx.HTTPError as exc:
            problem = f"{service} can't be reached"
            if waited + delay > patience:
                raise CallFailed(problem) from exc
        else:
            if response.status_code == 200:
                return response
            problem = f"{service}: {_detail(response)}"
            retry_after = response.headers.get("retry-after", "")
            if retry_after.replace(".", "", 1).isdigit():
                delay = float(retry_after) + 0.5
            if response.status_code not in _WORTH_WAITING or waited + delay > patience:
                raise CallFailed(problem)
        logger.warning("%s. Trying again in %.0f s", problem, delay)
        await asyncio.sleep(delay)
        waited += delay
        pause = min(pause * 2, 60)


def _detail(response: httpx.Response) -> str:
    """The gateway sends {"error": {"message": ...}}, the RAG service {"detail": ...}."""
    try:
        body = response.json()
        return str(body["error"]["message"] if "error" in body else body["detail"])
    except (ValueError, KeyError, TypeError):
        return f"HTTP {response.status_code}"
