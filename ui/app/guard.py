"""Keeps one visitor from using up the memory or the CPU of the UI.

It stands in front of Streamlit, because Streamlit accepts connections and files from
anybody, before there is a sign-in: each open page keeps a session in memory, and a file is
kept as soon as it arrives, also when no page has asked for one.

The counts are kept in this process, which is the only one, and hold no names.
"""

import time
from collections import Counter
from collections.abc import Awaitable, Callable, MutableMapping
from dataclasses import dataclass
from typing import Any

from app.network import visitor

Scope = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]
App = Callable[[Scope, Receive, Send], Awaitable[None]]

_UPLOAD = "/_stcore/upload_file/"


@dataclass(frozen=True)
class Limits:
    """Generous for a person, and for an office behind one address."""

    window_seconds: float = 60
    requests: int = 900  # in a window; a first visit takes about 60
    pages: int = 40  # opened in a window
    open_pages: int = 25  # at the same time
    # Files are up to 5 MB each and stay in memory while the page is open.
    upload_window_seconds: float = 600
    uploads: int = 8  # in an upload window
    # All visitors together, so that the container's 384 MB are enough.
    all_open_pages: int = 250
    all_uploads: int = 24


class _Counts:
    """How often each visitor did each thing since the window began."""

    def __init__(self, seconds: float, now: Callable[[], float]) -> None:
        self._seconds, self._now = seconds, now
        self._began = now()
        self._counts: Counter[tuple[str, str]] = Counter()

    def take(self, limits: dict[tuple[str, str], int]) -> bool:
        """Count one of each, or none of them if one is full."""
        now = self._now()
        if now - self._began >= self._seconds:
            self._began = now
            self._counts.clear()
        if any(self._counts[key] >= limit for key, limit in limits.items()):
            return False
        self._counts.update(limits.keys())
        return True


class Guard:
    """ASGI middleware. A refused visitor gets a 429, or no connection."""

    def __init__(
        self, app: App, limits: Limits | None = None, now: Callable[[], float] = time.monotonic
    ) -> None:
        self._app = app
        self._limits = limits or Limits()
        self._recent = _Counts(self._limits.window_seconds, now)
        self._uploads = _Counts(self._limits.upload_window_seconds, now)
        self._open: Counter[str] = Counter()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        who = _who(scope)
        if who is None:
            await self._app(scope, receive, send)
        elif scope["type"] == "websocket":
            await self._page(who, scope, receive, send)
        elif self._may_ask(who, scope):
            await self._app(scope, receive, send)
        else:
            await _refuse(send)

    def _may_ask(self, who: str, scope: Scope) -> bool:
        limits = self._limits
        if not self._recent.take({("request", who): limits.requests}):
            return False
        # Whatever isn't a preflight or a delete counts, not only what works.
        if _UPLOAD not in scope["path"] or scope["method"] in ("OPTIONS", "DELETE"):
            return True
        return self._uploads.take(
            {("upload", who): limits.uploads, ("upload", "everyone"): limits.all_uploads}
        )

    async def _page(self, who: str, scope: Scope, receive: Receive, send: Send) -> None:
        limits = self._limits
        if (
            self._open[who] >= limits.open_pages
            or self._open.total() >= limits.all_open_pages
            or not self._recent.take({("page", who): limits.pages})
        ):
            # Before the connection is accepted, this answers it with a 403.
            await send({"type": "websocket.close", "code": 1013})
            return
        self._open[who] += 1
        try:
            await self._app(scope, receive, send)
        finally:
            self._open[who] -= 1
            if not self._open[who]:
                del self._open[who]


def _who(scope: Scope) -> str | None:
    """None is for calls that didn't come through Caddy, which stands in front of every
    public site: the health check, and people on the computer that this runs on."""
    if scope["type"] not in ("http", "websocket"):
        return None
    forwarded = [value for name, value in scope["headers"] if name == b"x-forwarded-for"]
    return visitor(forwarded[-1].decode("latin-1")) if forwarded else None


async def _refuse(send: Send) -> None:
    headers = [(b"content-type", b"text/plain; charset=utf-8"), (b"retry-after", b"60")]
    await send({"type": "http.response.start", "status": 429, "headers": headers})
    body = b"Too many requests. Please wait a minute, then try again."
    await send({"type": "http.response.body", "body": body})
