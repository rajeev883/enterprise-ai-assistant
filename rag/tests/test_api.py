"""End to end over HTTP, with a real Postgres and ChromaDB and fake models."""

import httpx

from app.answer import NOT_FOUND
from tests.conftest import FakeGateway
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


async def test_unknown_source_is_404(client: httpx.AsyncClient) -> None:
    assert (await client.get("/sources/nope")).status_code == 404


async def test_metadata_lists_must_match_the_files(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/ingest", files=[("files", ("a.md", EXPENSES))], data={"urls": ["x", "y"]}
    )
    assert response.status_code == 400
