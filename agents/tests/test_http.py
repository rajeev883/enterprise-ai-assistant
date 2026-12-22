import httpx
import pytest

from app import http


async def _post(responses, patience, monkeypatch):
    waits = []

    async def sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(http.asyncio, "sleep", sleep)
    script = iter(responses)
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: next(script))) as client:
        response = await http.post_patiently(client, "Gateway", "http://g", {}, patience)
    return response, waits


def refused(status, message="slow down", **headers):
    return httpx.Response(status, json={"error": {"message": message}}, headers=headers)


async def test_waits_as_long_as_it_is_told_to(monkeypatch):
    script = [refused(429, **{"retry-after": "7"}), refused(502), httpx.Response(200)]
    response, waits = await _post(script, 60, monkeypatch)
    assert response.status_code == 200
    assert waits == [7.5, 10]


@pytest.mark.parametrize(
    ("response", "patience"),
    [
        (refused(402, "budget is used up"), 60),  # waiting won't help
        (refused(429, "budget is used up", **{"retry-after": "3600"}), 60),
    ],
)
async def test_gives_up_with_the_reason(response, patience, monkeypatch):
    with pytest.raises(http.CallFailed, match="budget is used up"):
        await _post([response], patience, monkeypatch)
