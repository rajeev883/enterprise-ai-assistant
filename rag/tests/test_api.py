"""End to end over HTTP, with a real Postgres and ChromaDB and fake models."""

import json

import asyncpg
import httpx
import pytest

from app import ratings
from app.answer import NOT_FOUND
from tests.conftest import FakeGateway, sse
from tests.pdf import make_pdf

EXPENSES = b"# Expenses\n\n## Hotels\n\nHotels cost at most 200 dollars a night.\n"
LEAVE = b"<main><h1>Leave</h1><h2>Sick leave</h2><p>Sick leave is 12 days a year.</p></main>"
SECURITY = make_pdf([["Badges expire after 90 days."]], "Security policy")


async def add(client: httpx.AsyncClient, *files: tuple[str, bytes]) -> list[dict]:
    response = await client.post("/ingest", files=[("files", file) for file in files])
    assert response.status_code == 200, response.text
    return response.json()


def cite_everything(body: dict) -> str:
    """A model that answers from passage 1 and a checker that agrees."""
    is_check = "Claims:" in body["messages"][1]["content"]
    return "1: SUPPORTED" if is_check else "The documents answer this [1]."


async def test_questions_are_answered_from_every_file_type(
    client: httpx.AsyncClient, gateway: FakeGateway
) -> None:
    gateway.reply = cite_everything
    added = await add(
        client, ("hr/expenses.md", EXPENSES), ("hr/leave.html", LEAVE), ("badges.pdf", SECURITY)
    )
    assert [item["status"] for item in added] == ["indexed"] * 3
    assert (await client.get("/health")).json() == {"status": "ok", "passages": 3}

    for question, source, section, page in [
        ("What do hotels cost?", "hr/expenses.md", "Hotels", None),
        ("How much sick leave is there?", "hr/leave.html", "Sick leave", None),
        ("When do badges expire?", "badges.pdf", "", 1),
    ]:
        body = (await client.post("/ask", json={"question": question})).json()
        assert (body["answer"], body["confidence"]) == ("The documents answer this [1].", "high")
        [citation] = body["citations"]
        found = (citation["source"], citation["section"], citation["page"])
        assert found == (source, section, page)
        opened = (await client.get(citation["link"])).json()
        assert opened["text"] == citation["text"]


async def test_only_changed_documents_are_processed(client: httpx.AsyncClient) -> None:
    await add(client, ("a.md", EXPENSES), ("b.html", LEAVE))
    again = await add(client, ("a.md", EXPENSES.replace(b"200", b"300")), ("b.html", LEAVE))
    assert [item["status"] for item in again] == ["indexed", "unchanged"]
    assert (await client.get("/health")).json()["passages"] == 2  # replaced, not added


async def test_a_bad_file_does_not_stop_the_others(client: httpx.AsyncClient) -> None:
    results = await add(client, ("a.docx", b"?"), ("b.md", EXPENSES))
    assert [item["status"] for item in results] == ["failed", "indexed"]


async def test_unanswerable_question_is_refused(
    client: httpx.AsyncClient, gateway: FakeGateway
) -> None:
    await add(client, ("a.md", EXPENSES))
    gateway.reply = lambda body: NOT_FOUND
    body = (await client.post("/ask", json={"question": "Who won the 1998 cup?"})).json()
    assert (body["answer"], body["found"], body["citations"]) == (NOT_FOUND, False, [])


async def test_gateway_limits_are_passed_on(
    client: httpx.AsyncClient, gateway: FakeGateway
) -> None:
    await add(client, ("a.md", EXPENSES))
    error = {"error": {"message": "Rate limit reached"}}
    gateway.reply = lambda body: httpx.Response(429, json=error, headers={"retry-after": "7"})
    response = await client.post("/ask", json={"question": "What do hotels cost?"})
    assert (response.status_code, response.headers["retry-after"]) == (429, "7")
    gateway.reply = lambda body: httpx.Response(401, json=error)
    response = await client.post("/ask", json={"question": "What do hotels cost?"})
    assert response.status_code == 503
    assert "GATEWAY_API_KEY" in response.json()["detail"]


@pytest.mark.parametrize("path", ["/ask", "/ask/stream"])
@pytest.mark.parametrize(
    ("body", "models"),
    [({}, ["smart", "cheap"]), ({"private": True}, ["private-smart", "private-cheap"])],
)
async def test_a_private_question_uses_only_the_private_models(
    client: httpx.AsyncClient, gateway: FakeGateway, path: str, body: dict, models: list[str]
) -> None:
    await add(client, ("a.md", EXPENSES))
    gateway.reply = lambda sent: (
        "1: SUPPORTED"
        if "Claims:" in sent["messages"][1]["content"]
        else "Hotels cost 200 dollars [1]."
    )
    response = await client.post(path, json={"question": "What do hotels cost?"} | body)
    assert "200 dollars" in response.text
    assert [sent["model"] for sent in gateway.requests] == models


async def ask_live(client: httpx.AsyncClient) -> list[dict]:
    response = await client.post("/ask/stream", json={"question": "What do hotels cost?"})
    assert response.status_code == 200
    return [json.loads(line) for line in response.text.splitlines()]


async def test_a_live_answer_ends_with_the_checked_one(
    client: httpx.AsyncClient, gateway: FakeGateway
) -> None:
    await add(client, ("a.md", EXPENSES))

    def reply(body: dict) -> str:
        if "Claims:" in body["messages"][1]["content"]:
            return "1: SUPPORTED\n2: UNSUPPORTED"
        return "Hotels cost 200 dollars [1]. Flights are free [1]."

    gateway.reply = reply
    *draft, last = await ask_live(client)
    assert "".join(part["draft"] for part in draft) == reply({"messages": [{}, {"content": ""}]})
    assert last["answer"]["answer"] == "Hotels cost 200 dollars [1]."
    assert last["answer"]["removed"] == ["Flights are free [1]."]
    body = {"question": "What do hotels cost?"}
    whole = (await client.post("/ask", json=body)).json()
    own = {"id", "details"}  # each answer has its own
    assert {k: v for k, v in whole.items() if k not in own} == {
        k: v for k, v in last["answer"].items() if k not in own
    }


@pytest.mark.parametrize("path", ["/ask", "/ask/stream"])
async def test_an_answer_says_how_it_was_made(
    client: httpx.AsyncClient, gateway: FakeGateway, path: str
) -> None:
    await add(client, ("a.md", EXPENSES), ("b.html", LEAVE))
    gateway.reply = cite_everything
    for _ in range(2):  # the second answer must not list the calls of the first
        response = await client.post(path, json={"question": "What do hotels cost?"})
        last = json.loads(response.text.splitlines()[-1])
        details = last.get("answer" if path.endswith("stream") else "", last)["details"]
        assert [(p["number"], p["title"], p["cited"]) for p in details["passages"]] == [
            (1, "Expenses", True),
            (2, "Leave", False),
        ]
        draft, check = details["calls"]
        for call, alias, cost in ((draft, "smart", 0.002), (check, "cheap", 0.001)):
            assert (call["provider"], call["model"]) == ("fake", f"{alias}-model")
            assert (call["cost_usd"], call["from_backup"]) == (cost, alias == "cheap")
        assert details["seconds"] >= details["search_seconds"] > 0


RATED = "11111111-1111-4111-8111-111111111111"


async def test_a_rating_can_be_changed_and_withdrawn(client: httpx.AsyncClient) -> None:
    url = f"/ratings/{RATED}"
    text = {"question": "Hotels?", "answer": "200 dollars."}
    assert (await client.put(url, json={"helpful": True, **text})).status_code == 204
    assert (await client.put(url, json={"helpful": False, **text})).status_code == 204
    found = (await client.get("/ratings")).json()
    assert (found["helpful"], found["unhelpful"]) == (0, 1)
    [latest] = found["latest_unhelpful"]
    assert (latest["question"], latest["answer"]) == ("Hotels?", "200 dollars.")
    assert (await client.delete(url)).status_code == 204
    assert (await client.get("/ratings")).json()["unhelpful"] == 0


async def test_a_rating_needs_no_text(client: httpx.AsyncClient) -> None:
    await client.put(f"/ratings/{RATED}", json={"helpful": False})
    [latest] = (await client.get("/ratings")).json()["latest_unhelpful"]
    assert (latest["question"], latest["answer"]) == (None, None)


async def test_ratings_are_deleted_after_90_days(
    client: httpx.AsyncClient, database_url: str
) -> None:
    async with asyncpg.create_pool(database_url, min_size=1) as pool:
        await pool.execute(
            "INSERT INTO ratings (answer_id, helpful, ts) VALUES "
            "(gen_random_uuid(), true, now() - interval '91 days'), "
            "(gen_random_uuid(), true, now() - interval '89 days')"
        )
        await ratings.forget_old(pool)
        assert await pool.fetchval("SELECT count(*) FROM ratings") == 1


@pytest.mark.parametrize(
    ("reply", "status", "detail"),
    [
        (httpx.Response(429, json={"error": {"message": "Slow down"}}), 429, "Slow down"),
        (httpx.Response(200, text=sse("Hotels cost", None)), 502, "cut off"),
        (httpx.Response(200, text=sse("Hotels cost", "length")), 502, "passed its limit"),
        (
            httpx.Response(200, text='data: {"error": {"message": "Provider died"}}\n\n'),
            502,
            "Provider died",
        ),
    ],
)
async def test_a_live_answer_reports_failures_in_its_last_line(
    client: httpx.AsyncClient,
    gateway: FakeGateway,
    reply: httpx.Response,
    status: int,
    detail: str,
) -> None:
    await add(client, ("a.md", EXPENSES))
    gateway.reply = lambda body: reply
    last = (await ask_live(client))[-1]
    assert last["error"]["status"] == status
    assert detail in last["error"]["detail"]


async def test_unknown_source_is_404(client: httpx.AsyncClient) -> None:
    assert (await client.get("/sources/nope")).status_code == 404


async def test_metadata_lists_must_match_the_files(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/ingest", files=[("files", ("a.md", EXPENSES))], data={"urls": ["x", "y"]}
    )
    assert response.status_code == 400
