"""Calls to the other services. Every failure becomes a Problem that a person can act on."""

import json
import math
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx

from app import login, tracing

# An answer can take minutes on a slow model. The services have shorter limits inside.
client = httpx.Client(timeout=httpx.Timeout(300, connect=3))


@dataclass(frozen=True)
class Service:
    name: str
    url: str
    profile: str  # the Docker Compose profile that starts it


GATEWAY = Service(
    "The gateway", os.environ.get("GATEWAY_ADMIN_URL") or "http://localhost:8000", "gateway"
)
DOCUMENTS = Service("Document search", os.environ.get("RAG_URL") or "http://localhost:8001", "rag")
AGENTS = Service(
    "The agent service", os.environ.get("AGENTS_URL") or "http://localhost:8002", "agents"
)


# Only the admin's live charts read it. It has no login, so it must never be public.
PROMETHEUS = Service(
    "Prometheus",
    os.environ.get("PROMETHEUS_INTERNAL_URL") or "http://localhost:9090",
    "gateway --profile observability",
)


@dataclass
class Problem(Exception):
    title: str
    advice: str = ""
    command: str = ""  # to type into PowerShell or a terminal
    detail: str = ""  # what the service said, for whoever has to debug it
    for_admin: bool = False  # only the person who runs the site can do what it advises
    status: int | None = None


# --- document search ---


def passage_count() -> int:
    return int(_call(DOCUMENTS, "GET", "/health")["passages"])


def ask(question: str) -> Iterator[str | dict[str, Any]]:
    """The draft in pieces, then the checked answer. Guests' questions stay away from free
    AI plans that learn from them, or that may not serve every country."""
    return _answer("/ask/stream", {"question": question, "private": login.is_guest()})


def _answer(path: str, body: dict[str, Any], audience: str = "") -> Iterator[str | dict[str, Any]]:
    with (
        tracing.action("question") as headers,
        _request(DOCUMENTS, "POST", path, audience, json=body, headers=headers) as response,
    ):
        for line in response.iter_lines():
            event = json.loads(line)
            if "error" in event:
                error = event["error"]
                raise explain(error["detail"], error["status"], error["retry_after"])
            if "answer" in event:
                yield event["answer"]
                return
            yield event["draft"]
        raise Problem("The answer was cut off", "Please ask again.")


# --- one's own PDFs, in document search ---

_OWN = "documents"  # these calls carry a token that says who is asking


def uploads() -> dict[str, Any]:
    """The person's PDFs, and what they may still do today."""
    found: dict[str, Any] = _call(DOCUMENTS, "GET", "/uploads", _OWN)
    return found


def add_upload(name: str, content: bytes) -> dict[str, Any]:
    headers = {"X-File-Name": quote(name, safe=""), "Content-Type": "application/pdf"}
    added: dict[str, Any] = _call(
        DOCUMENTS, "POST", "/uploads", _OWN, content=content, headers=headers
    )
    return added


def delete_upload(upload_id: str) -> None:
    _call(DOCUMENTS, "DELETE", f"/uploads/{quote(upload_id, safe='')}", _OWN)


def ask_upload(upload_id: str, question: str) -> Iterator[str | dict[str, Any]]:
    return _answer(f"/uploads/{quote(upload_id, safe='')}/ask/stream", {"question": question}, _OWN)


def rate(answer_id: str, helpful: bool, text: tuple[str, str] | None) -> None:
    """The text is the question and the answer, if they may be stored."""
    question, answer = text or (None, None)
    body = {"helpful": helpful, "question": question, "answer": answer}
    _call(DOCUMENTS, "PUT", f"/ratings/{quote(answer_id, safe='')}", json=body)


def withdraw_rating(answer_id: str) -> None:
    _call(DOCUMENTS, "DELETE", f"/ratings/{quote(answer_id, safe='')}")


def ratings(days: int) -> dict[str, Any]:
    found: dict[str, Any] = _call(DOCUMENTS, "GET", "/ratings", params={"days": days})
    return found


# --- agents ---


def start_run(message: str) -> str:
    with tracing.action("task") as headers:
        return str(_call(AGENTS, "POST", "/runs", json={"message": message}, headers=headers)["id"])


def run(run_id: str) -> dict[str, Any]:
    found: dict[str, Any] = _call(AGENTS, "GET", f"/runs/{quote(run_id, safe='')}")
    return found


def recent_runs() -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = _call(AGENTS, "GET", "/runs")
    return found


def approvals() -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = _call(AGENTS, "GET", "/approvals")
    return found


def decide(
    approval_id: str, decision: str, args: dict[str, Any] | None = None, note: str = ""
) -> None:
    body = {"decision": decision, "args": args, "note": note}
    with tracing.action("decision") as headers:
        _call(AGENTS, "POST", f"/approvals/{approval_id}", json=body, headers=headers)


def memory() -> dict[str, Any]:
    found: dict[str, Any] = _call(AGENTS, "GET", "/memory")
    return found


def forget_preference(key: str) -> None:
    _call(AGENTS, "DELETE", f"/memory/preferences/{quote(key, safe='')}")


def forget_note(note_id: str) -> None:
    _call(AGENTS, "DELETE", f"/memory/notes/{quote(note_id, safe='')}")


# --- gateway ---


def traffic(days: int, timezone: str) -> dict[str, Any]:
    params = {"days": days, "timezone": timezone}
    found: dict[str, Any] = _call(GATEWAY, "GET", "/status", params=params)
    return found


class Admin:
    def __init__(self, key: str) -> None:
        self._headers = {"X-Admin-Key": key}

    def _admin(self, method: str, path: str, **body: Any) -> Any:
        return _call(
            GATEWAY, method, f"/admin{path}", json=body or None, headers=dict(self._headers)
        )

    def teams(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = self._admin("GET", "/teams")
        return found

    def usage(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = self._admin("GET", "/usage")
        return found

    def create_team(self, name: str, budget: float) -> int:
        team = self._admin("POST", "/teams", name=name, monthly_budget_usd=f"{budget:.2f}")
        return int(team["id"])

    def change_team(self, team_id: int, budget: float, requests: int, tokens: int) -> None:
        self._admin(
            "PATCH",
            f"/teams/{team_id}",
            monthly_budget_usd=f"{budget:.2f}",
            rpm_limit=requests,
            tpm_limit=tokens,
        )

    def create_key(self, team_id: int) -> str:
        return str(self._admin("POST", f"/teams/{team_id}/keys")["key"])

    def revoke_key(self, key_id: int) -> None:
        self._admin("DELETE", f"/keys/{key_id}")


def is_up(url: str) -> bool:
    try:
        return client.get(url, timeout=1).status_code == 200
    except httpx.HTTPError:
        return False


# --- live numbers ---


def measure(query: str, start: int, end: int, step: int) -> dict[int, float]:
    """One line of a chart, from Prometheus: the time of each point, and its value. Points
    without a value, such as the median of nothing, are left out."""
    params = {"query": query, "start": start, "end": end, "step": step}
    found = _call(PROMETHEUS, "GET", "/api/v1/query_range", params=params)["data"]["result"]
    points = found[0]["values"] if found else []
    return {int(time): float(value) for time, value in points if math.isfinite(float(value))}


# --- shared ---


def _call(service: Service, method: str, path: str, audience: str = "", **kwargs: Any) -> Any:
    with _request(service, method, path, audience, **kwargs) as response:
        response.read()
        return response.json() if response.content else None


@contextmanager
def _request(
    service: Service, method: str, path: str, audience: str = "", **kwargs: Any
) -> Iterator[httpx.Response]:
    """With an audience, the call says who is asking. The agents always need to know."""
    headers = tracing.UNTRACED | kwargs.pop("headers", {})
    audience = audience or ("agents" if service is AGENTS else "")
    if audience:
        try:
            headers |= login.headers(audience)
        except login.NotSignedIn as exc:
            raise Problem("You are signed out", "Reload the page to sign in again.") from exc
    try:
        with client.stream(method, service.url + path, headers=headers, **kwargs) as response:
            if response.is_error:
                response.read()
                raise explain(
                    _detail(response), response.status_code, response.headers.get("retry-after")
                )
            yield response
    except httpx.TimeoutException as exc:
        raise Problem(f"{service.name} took too long to answer", "Please try again.") from exc
    except httpx.HTTPError as exc:
        raise Problem(
            f"{service.name} isn't running",
            "Open PowerShell in the project folder, run this, then reload the page:",
            f"docker compose --profile {service.profile} up -d --wait",
            str(exc),
            for_admin=True,
        ) from exc


def _detail(response: httpx.Response) -> str:
    """The gateway sends {"error": {"message": ...}}, the other services {"detail": ...}.
    FastAPI's own checks send a list as the detail."""
    try:
        body = response.json()
        if "error" in body:
            return str(body["error"]["message"])
        if isinstance(body["detail"], list):
            return "; ".join(str(problem["msg"]) for problem in body["detail"])
        return str(body["detail"])
    except (ValueError, KeyError, TypeError):
        return f"HTTP {response.status_code}"


def explain(detail: str, status: int | None = None, retry_after: str | None = None) -> Problem:
    """Turn a service's error into what happened and what to do about it. Runs store
    only the text of their error, so the text decides where there is no status."""
    text = detail.lower()
    if "gateway_api_key" in text:
        return Problem(
            "The assistant has no working key for the gateway",
            "Create a key on the Admin page. It shows you where to put it.",
            detail=detail,
            status=status,
            for_admin=True,
        )
    if "auth_secret" in text:
        return Problem(
            "The services don't accept this login",
            "AUTH_SECRET in the .env file must be the same for all services. Start them again.",
            detail=detail,
            status=status,
            for_admin=True,
        )
    if status == 402 or "monthly budget" in text:
        return Problem(
            "This month's budget is used up",
            "Raise the team's budget on the Admin page. That works at once.",
            detail=detail,
            status=status,
            for_admin=True,
        )
    if "daily limit for pdfs" in text or "limit for tasks is reached" in text:
        return Problem(detail, status=status)
    if status == 429 or "http 429" in text or "rate limit" in text:
        return Problem(
            "The AI model's limit is reached for now",
            f"Free plans allow only a few requests a minute and a fixed number a day. "
            f"{_when(retry_after)}",
            detail=detail,
            status=status,
        )
    if "allowed recipients" in text:
        return Problem(
            "This address isn't allowed",
            "Only the addresses and domains in ALLOWED_RECIPIENTS in the .env file can get email.",
            detail=detail,
            status=status,
            for_admin=True,
        )
    if "providers failed" in text or "no provider" in text or "is failing" in text:
        return Problem(
            "No AI model could answer",
            "Try again in a minute. If it keeps failing, check the model keys in the .env file.",
            detail=detail,
            status=status,
            for_admin=True,
        )
    if "llm gateway:" in text:
        # What a provider answered can name the account, which is nobody else's business.
        return Problem(
            "The AI model couldn't answer this",
            "Try again, or ask in other words.",
            detail=detail,
            status=status,
        )
    # Errors about what the person typed are short and clear enough as they are.
    return Problem(detail, status=status)


def _when(retry_after: str | None) -> str:
    if not retry_after or not re.fullmatch(r"\d+(\.\d+)?", retry_after):
        return "Try again in a minute. If that doesn't help, the day's limit is used up."
    seconds = float(retry_after)
    if seconds < 90:
        return f"Try again in {round(seconds) + 1} seconds."
    if seconds < 5400:
        return f"Try again in {round(seconds / 60)} minutes."
    return f"Try again in about {round(seconds / 3600)} hours."
