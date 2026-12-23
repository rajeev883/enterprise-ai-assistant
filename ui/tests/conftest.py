"""The other services, faked. Pages run for real, without a browser."""

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from streamlit.testing.v1 import AppTest

from app import services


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


def shown(app: AppTest) -> str:
    """All text on the page, without the backslashes that keep it from being formatted."""
    kinds = ("title", "markdown", "caption", "text", "code", "error", "warning", "info")
    values = [str(element.value) for kind in kinds for element in app.get(kind)]
    values += [block.label for block in (*app.expander, *app.get("status"))]
    return "\n".join(values).replace("\\", "")


def press(app: AppTest, label: str) -> AppTest:
    [button] = [button for button in app.button if button.label == label]
    button.click().run()
    assert not app.exception
    return app
