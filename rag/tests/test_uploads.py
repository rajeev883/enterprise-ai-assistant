"""People's own PDFs: who can read them, for how long, and how many there can be."""

import io
import json
import time
import uuid
import zlib
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

import asyncpg
import chromadb
import httpx
import jwt
import pytest
from pypdf import PdfWriter

from app.auth import key
from app.config import Settings
from app.main import Overrides, create_app
from app.uploads import Limits
from tests.conftest import FakeEmbedder, FakeGateway, FakeReranker
from tests.pdf import make_pdf
from tests.test_api import EXPENSES, add, cite_everything

SECRET = "a-long-random-value-only-for-tests"
LEASE = make_pdf([["The rent is 900 euros."], ["Pets need permission."]], "Microsoft Word - x")
Open = Callable[..., "asynccontextmanager[httpx.AsyncClient]"]


def as_(person: str, guest: bool = False, **claims: object) -> dict[str, str]:
    values = {"sub": person, "aud": "documents", "exp": time.time() + 60, "guest": guest}
    token = jwt.encode(values | claims, key(SECRET), "HS256")
    return {"Authorization": f"Bearer {token}"}


ANN, BOB = as_("ann"), as_("bob")


@pytest.fixture
def service(database_url: str, gateway: FakeGateway, tmp_path: Path) -> Open:
    @asynccontextmanager
    async def open_(**limits: object) -> AsyncIterator[httpx.AsyncClient]:
        settings = Settings(
            database_url=database_url,
            index_dir=tmp_path / "index",
            gateway_api_key="gw_test",
            embedding_model=f"fake-{uuid.uuid4().hex}",
            auth_secret=SECRET,
        )
        chroma = chromadb.EphemeralClient()
        overrides = Overrides(FakeEmbedder(), FakeReranker(), chroma, gateway, Limits(**limits))
        app = create_app(settings, overrides)
        transport = httpx.ASGITransport(app=app)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=transport, base_url="http://rag") as client,
        ):
            yield client

    gateway.reply = cite_everything
    return open_


async def upload(
    client: httpx.AsyncClient, person: dict[str, str], content: bytes = LEASE, name: str = "a.pdf"
) -> httpx.Response:
    headers = person | {"X-File-Name": quote(name)}
    return await client.post("/uploads", content=content, headers=headers)


async def ask(
    client: httpx.AsyncClient, person: dict[str, str], id_: str, question: str = "What is the rent?"
) -> httpx.Response:
    body = {"question": question}
    return await client.post(f"/uploads/{id_}/ask/stream", json=body, headers=person)


def last(response: httpx.Response) -> dict:
    assert response.status_code == 200, response.text
    return json.loads(response.text.splitlines()[-1])


async def test_a_question_is_answered_from_ones_own_pdf(
    service: Open, gateway: FakeGateway
) -> None:
    async with service() as client:
        added = (await upload(client, ANN, name="C:\\Mina\\Léase.PDF")).json()
        assert (added["name"], added["pages"]) == ("Léase.pdf", 2)
        answer = last(await ask(client, ANN, added["id"]))["answer"]
    assert (answer["found"], answer["private"]) == (True, True)
    assert len(answer["details"]["calls"]) == 2
    [citation] = answer["citations"]
    assert (citation["title"], citation["page"], citation["link"]) == ("Léase", 1, "")
    assert "900 euros" in citation["text"]
    # Only providers that don't train on it may see the text.
    assert [request["model"] for request in gateway.requests] == ["private-smart", "private-cheap"]


async def test_a_citation_names_the_right_page_of_a_short_pdf(service: Open) -> None:
    async with service() as client:
        id_ = (await upload(client, ANN)).json()["id"]
        [citation] = last(await ask(client, ANN, id_, "Do pets need permission?"))["answer"][
            "citations"
        ]
    assert (citation["page"], citation["text"]) == (2, "Pets need permission.")


async def test_nobody_else_can_see_ask_or_delete_it(service: Open, gateway: FakeGateway) -> None:
    async with service() as client:
        id_ = (await upload(client, ANN)).json()["id"]
        assert (await client.get("/uploads", headers=BOB)).json()["files"] == []
        assert (await ask(client, BOB, id_)).status_code == 404
        await client.delete(f"/uploads/{id_}", headers=BOB)
        assert len((await client.get("/uploads", headers=ANN)).json()["files"]) == 1
        # Bob's own PDF with the same name, and the same question.
        other = make_pdf([["The rent is 100 euros."]], "Lease")
        bobs = (await upload(client, BOB, other)).json()["id"]
        await ask(client, BOB, bobs)
        prompts = [request["messages"][1]["content"] for request in gateway.requests]
        assert prompts and all("900 euros" not in prompt for prompt in prompts)


async def test_the_shared_search_is_not_affected(service: Open, gateway: FakeGateway) -> None:
    async def shared() -> tuple[object, list[dict]]:
        gateway.requests.clear()
        body = {"question": "What do hotels cost, and what is the rent?"}
        answer = (await client.post("/ask", json=body)).json()
        del answer["id"], answer["details"]  # different each time
        return answer, list(gateway.requests)

    async with service() as client:
        await add(client, ("hr/expenses.md", EXPENSES))
        before = await shared()
        id_ = (await upload(client, ANN)).json()["id"]
        await ask(client, ANN, id_)
        assert await shared() == before
        assert (await client.get("/health")).json()["passages"] == 1
        # And the other way round: the PDF's answer has nothing from the shared documents.
        gateway.requests.clear()
        await ask(client, ANN, id_, "What do hotels cost?")
        assert "200 dollars" not in json.dumps(gateway.requests)


@pytest.mark.parametrize(
    "headers",
    [
        {},
        as_("ann", aud="agents"),
        as_("ann", exp=time.time() - 60),
        {"Authorization": f"Bearer {jwt.encode({'sub': 'ann'}, 'x' * 32, 'HS256')}"},
    ],
)
async def test_a_valid_token_for_this_service_is_needed(service: Open, headers: dict) -> None:
    async with service() as client:
        for response in (
            await client.get("/uploads", headers=headers),
            await upload(client, headers),
            await ask(client, headers, str(uuid.uuid4())),
            await client.delete(f"/uploads/{uuid.uuid4()}", headers=headers),
        ):
            assert response.status_code == 401
            assert "AUTH_SECRET" in response.json()["detail"]


async def test_a_pdf_is_gone_after_a_day_or_when_deleted(service: Open, database_url: str) -> None:
    async with service() as client:
        first, second = [(await upload(client, ANN)).json()["id"] for _ in range(2)]
        assert (await client.delete(f"/uploads/{first}", headers=ANN)).status_code == 204
        connection = await asyncpg.connect(database_url)
        assert await connection.fetchval("SELECT count(*) FROM uploads") == 1
        await connection.execute("UPDATE uploads SET expires_at = now()")
        # Out of reach at once, even before the row is deleted.
        assert (await ask(client, ANN, second)).status_code == 404
        assert (await client.get("/uploads", headers=ANN)).json()["files"] == []
        await client._transport.app.state.uploads.clean_up()  # type: ignore[attr-defined]
        assert await connection.fetchval("SELECT count(*) FROM uploads") == 0
        await connection.close()


async def test_there_is_a_limit_on_files_and_on_uploads_a_day(service: Open) -> None:
    async with service() as client:
        ids = [(await upload(client, ANN)).json()["id"] for _ in range(3)]
        full = await upload(client, ANN)
        assert (full.status_code, "3 PDFs at a time" in full.json()["detail"]) == (409, True)
        for id_ in ids:  # deleting makes room, but doesn't reset the day
            await client.delete(f"/uploads/{id_}", headers=ANN)
        assert (await client.get("/uploads", headers=ANN)).json()["uploads_left"] == 2
        assert [(await upload(client, ANN)).status_code for _ in range(3)] == [200, 200, 429]
        assert (await upload(client, BOB)).status_code == 200


async def test_guests_have_fewer_and_cannot_use_up_everyones(service: Open) -> None:
    async with service(all_guests={"upload": 2, "question": 1}) as client:
        guests = [as_(f"guest-{n}", guest=True) for n in range(3)]
        id_ = (await upload(client, guests[0])).json()["id"]
        assert (await upload(client, guests[0])).status_code == 409
        assert (await upload(client, guests[1])).status_code == 200
        refused = await upload(client, guests[2])
        assert (refused.status_code, "all visitors" in refused.json()["detail"]) == (429, True)
        assert "answer" in last(await ask(client, guests[0], id_))
        assert (await ask(client, guests[0], id_)).status_code == 429
        assert (await upload(client, ANN)).status_code == 200


async def test_a_question_without_an_answer_does_not_count(
    service: Open, gateway: FakeGateway
) -> None:
    async with service(per_person={"upload": 5, "question": 1}) as client:
        id_ = (await upload(client, ANN)).json()["id"]
        gateway.reply = lambda body: httpx.Response(429, json={"error": {"message": "Slow"}})
        assert last(await ask(client, ANN, id_))["error"]["status"] == 429
        gateway.reply = cite_everything
        assert "answer" in last(await ask(client, ANN, id_))
        assert (await ask(client, ANN, id_)).status_code == 429


def with_password() -> bytes:
    writer = PdfWriter()
    writer.append(io.BytesIO(LEASE))
    writer.encrypt("secret", algorithm="RC4-128")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def bomb() -> bytes:
    """A few hundred kilobytes that unpack into a page with millions of words."""
    text = b"BT /F1 12 Tf " + b"(word word) Tj T* " * 4_000_000 + b"ET"
    packed = zlib.compress(text, 9)
    plain = make_pdf([["x"]], "Bomb")
    start, end = plain.index(b"5 0 obj"), plain.index(b"6 0 obj")
    head = f"5 0 obj\n<< /Filter /FlateDecode /Length {len(packed)} >>\nstream\n".encode()
    return plain[:start] + head + packed + b"\nendstream\nendobj\n" + plain[end:]


@pytest.mark.parametrize(
    ("content", "status", "says"),
    [
        (b"PK\x03\x04 a Word file", 400, "Only PDF files"),
        (b"%PDF-1.7 and then nonsense", 400, "not a readable PDF"),
        (make_pdf([[""]], "Scan"), 400, "may be a scan"),
        (make_pdf([["Page"]] * 51, "Long"), 400, "51 pages"),
        (with_password(), 400, "password"),
        (b"%PDF-" + b"x" * 5 * 1024 * 1024, 413, "5 MB"),
    ],
    ids=["other", "damaged", "scan", "long", "password", "big"],
)
async def test_a_file_that_cannot_be_used_says_why(
    service: Open, content: bytes, status: int, says: str
) -> None:
    async with service() as client:
        response = await upload(client, ANN, content)
        assert (response.status_code, says in response.json()["detail"]) == (status, True)
        assert (await client.get("/uploads", headers=ANN)).json()["files"] == []


async def test_a_pdf_bomb_does_not_take_the_service_down(service: Open) -> None:
    async with service() as client:
        response = await upload(client, ANN, bomb())
        assert response.status_code == 400, response.text
        assert (await upload(client, ANN)).status_code == 200
