"""The other services, faked. Pages run for real, without a browser."""

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from streamlit.testing.v1 import AppTest

from app import login, services
from app.login import Settings

MAIN = str(Path(__file__).parent.parent / "main.py")


class FakeServices:
    """Maps "METHOD /path" to a reply: JSON, a response, or a function of the request's
    body. Anything else is a service that isn't running."""

    def __init__(self) -> None:
        self.replies: dict[str, Any] = {"GET /approvals": [], "GET /health": {"passages": 5}}
        self.requests: list[tuple[str, Any]] = []
        self.file_names: list[str] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        call = f"{request.method} {request.url.path}"
        is_pdf = request.headers.get("content-type") == "application/pdf"
        body = json.loads(request.content or "null") if not is_pdf else request.content
        if is_pdf:
            self.file_names.append(request.headers["x-file-name"])
        self.requests.append((call, body))
        if call not in self.replies:
            raise httpx.ConnectError("refused")
        reply = self.replies[call]
        if callable(reply):
            reply = reply(body)
        return reply if isinstance(reply, httpx.Response) else httpx.Response(200, json=reply)

    def sent(self, call: str) -> list[Any]:
        return [body for made, body in self.requests if made == call]


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeServices:
    fake = FakeServices()
    client = httpx.Client(transport=httpx.MockTransport(fake.handle))
    monkeypatch.setattr(services, "client", client)
    return fake


def _script(name: str) -> None:
    import importlib

    importlib.import_module(f"app.{name}").page()


@pytest.fixture
def open_page() -> Callable[[str], AppTest]:
    def open_(name: str) -> AppTest:
        app = AppTest.from_function(_script, args=(name,), default_timeout=20).run()
        assert not app.exception
        return app

    return open_


@pytest.fixture
def visit(monkeypatch, fake):
    """Open the site with these settings, as this person."""

    def visit_(env, email=None, host="assistant.example.com", **claims):
        user = {"is_logged_in": False}
        if email:
            user = {"is_logged_in": True, "sub": "g-1", "email": email, "email_verified": True}
        monkeypatch.setattr(login, "settings", Settings.from_env(env))
        monkeypatch.setattr(login, "_user", lambda: user | claims)
        monkeypatch.setattr(login.st.context.__class__, "headers", {"Host": host})
        # AppTest can't list the pages of st.navigation, so note what it is given.
        pages = []
        real = login.st.navigation

        def navigation(given):
            pages.extend(page.title for page in given)
            return real(given)

        monkeypatch.setattr(login.st, "navigation", navigation)
        app = AppTest.from_file(MAIN, default_timeout=20).run()
        assert not app.exception
        return app, pages

    return visit_


def shown(app: AppTest) -> str:
    """All text on the page, without the backslashes that keep it from being formatted
    and the marks on the numbers of the sources."""
    kinds = ("title", "markdown", "caption", "text", "code", "error", "warning", "info")
    values = [str(element.value) for kind in kinds for element in app.get(kind)]
    values += [block.label for block in (*app.expander, *app.get("status"))]
    text = "\n".join(values).replace("\\", "")
    return re.sub(r":yellow-background\[(\[\d+\])\]", r"\1", text)


def press(app: AppTest, label: str) -> AppTest:
    [button] = [button for button in app.button if button.label == label]
    button.click().run()
    assert not app.exception
    return app
