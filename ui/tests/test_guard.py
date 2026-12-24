"""One visitor can't use up the UI's memory or CPU."""

import asyncio

import pytest

from app.guard import Guard, Limits
from app.network import visitor

LIMITS = Limits(requests=5, pages=4, open_pages=2, uploads=2, all_open_pages=3, all_uploads=3)
UPLOAD = "/_stcore/upload_file/session/file"


class Site:
    """The guard in front of an app that keeps every page open until it is closed."""

    def __init__(self):
        self.time = 0.0
        self.close = asyncio.Event()
        self.open = []
        self.guard = Guard(self.app, LIMITS, now=lambda: self.time)

    async def app(self, scope, receive, send):
        if scope["type"] == "websocket":
            await send({"type": "websocket.accept"})
            await self.close.wait()
        else:
            await send({"type": "http.response.start", "status": 200, "headers": []})

    async def call(self, address, type_="http", path="/", method="GET"):
        headers = [(b"x-forwarded-for", address.encode())] if address else []
        scope = {"type": type_, "path": path, "method": method, "headers": headers}
        sent = asyncio.Queue()
        task = asyncio.create_task(self.guard(scope, None, sent.put))
        first = await asyncio.wait_for(sent.get(), 1)
        if first["type"] == "websocket.accept":
            self.open.append(task)
        else:
            await task
        return first.get("status", first["type"])

    async def close_all(self):
        self.close.set()
        await asyncio.gather(*self.open)
        self.close.clear()


def test_requests_are_limited_for_each_visitor_and_minute():
    async def run():
        site = Site()
        assert [await site.call("203.0.113.1") for _ in range(6)] == [200] * 5 + [429]
        # The visitor can't pose as somebody else, who isn't affected.
        assert await site.call("9.9.9.9, 203.0.113.1") == 429
        assert await site.call("203.0.113.2") == 200
        site.time = 61
        assert await site.call("203.0.113.1") == 200

    asyncio.run(run())


def test_uploads_are_limited_also_for_all_together():
    async def run():
        site = Site()

        def put(address):
            return site.call(address, path=UPLOAD, method="PUT")

        assert [await put("203.0.113.1") for _ in range(3)] == [200, 200, 429]
        assert await put("203.0.113.2") == 200
        assert await put("203.0.113.3") == 429
        assert await site.call("203.0.113.3", path=UPLOAD, method="DELETE") == 200
        site.time = 601
        assert await put("203.0.113.1") == 200

    asyncio.run(run())


def test_open_pages_are_limited_until_some_are_closed():
    async def run():
        site = Site()

        def page(address):
            return site.call(address, "websocket")

        yes, no = "websocket.accept", "websocket.close"
        assert [await page("203.0.113.1") for _ in range(3)] == [yes, yes, no]
        assert await page("203.0.113.2") == yes
        assert await page("203.0.113.3") == no  # three are open in all
        await site.close_all()
        assert [await page("203.0.113.1") for _ in range(2)] == [yes, yes]
        await site.close_all()
        assert await page("203.0.113.1") == no  # opening and closing has a limit too

    asyncio.run(run())


def test_the_health_check_and_the_own_computer_have_no_limit():
    async def run():
        site = Site()
        assert {await site.call(None) for _ in range(50)} == {200}

    asyncio.run(run())


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, None),
        ("", None),
        ("203.0.113.7", "203.0.113.7"),
        ("1.1.1.1, 203.0.113.7", "203.0.113.7"),
        ("2001:db8:1:2::5", "2001:db8:1:2::/64"),
        ("nonsense", "unknown"),
    ],
)
def test_who_a_visitor_is(header, expected):
    assert visitor(header) == expected
