"""Whole runs against a real Postgres: API, checkpoints, approvals and audit trail."""

import asyncio
import time
from uuid import UUID

import httpx
import jwt
import pytest
from conftest import FakeNotes, ScriptedModel, calls, says
from scripts import AFTER_APPROVAL, REQUEST, SENT_BODY, UNTIL_APPROVAL

from app import auth
from app.config import Limits, Settings
from app.gateway import GatewayError
from app.main import create_app
from app.replay import Mismatch, replay
from app.services import Overrides, advance, open_store

SECRET = "a-long-random-value-only-for-tests"


def signed_in(user, secret=SECRET, **claims):
    """What the UI sends for a person who is logged in."""
    claims = {"sub": user, "aud": "agents", "exp": time.time() + 60} | claims
    return {"Authorization": f"Bearer {jwt.encode(claims, auth.key(secret), 'HS256')}"}


class Service:
    """The API, and a worker that runs a queued run when the test says so."""

    def __init__(self, database_url, search, notes):
        self.settings = Settings(database_url=database_url, patience_seconds=0, auth_secret=SECRET)
        self.queue = []
        self.search = search
        self.notes = notes

    async def enqueue(self, run_id):
        self.queue.append(run_id)

    async def work(self, *replies, model=None, **limits):
        """Each call is a new worker process, as far as memory goes."""
        settings = self.settings
        if limits:
            settings = Settings(database_url=settings.database_url, limits=Limits(**limits))
        transport = httpx.MockTransport(self.search.handle)
        overrides = Overrides(model or ScriptedModel(*replies), self.notes, transport)
        return await advance(self.queue.pop(0), settings, overrides)

    async def start(self, message=REQUEST):
        response = await self.api.post("/runs", json={"message": message})
        assert response.status_code == 202
        return response.json()["id"]

    async def get(self, path, **kwargs):
        return (await self.api.get(path, **kwargs)).json()

    async def sql(self, query):
        async with open_store(self.settings) as (_, store):
            return await store._all(query)


@pytest.fixture
async def service(database_url, search):
    notes = FakeNotes()
    service = Service(database_url, search, notes)
    app = service.app = create_app(service.settings, service.enqueue, notes)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://agents",
            headers=signed_in("demo"),
        ) as service.api,
    ):
        yield service


async def _until_approval(service):
    run_id = await service.start()
    assert await service.work(*UNTIL_APPROVAL) == "waiting"
    [approval] = await service.get("/approvals")
    return run_id, approval


async def test_a_run_from_question_to_sent_email(service):
    run_id, approval = await _until_approval(service)
    assert approval["action"] == "send_email"
    assert approval["request"] == REQUEST
    assert (await service.get(f"/runs/{run_id}"))["status"] == "waiting"
    assert await service.sql("SELECT * FROM outbox") == []

    response = await service.api.post(f"/approvals/{approval['id']}", json={"decision": "approve"})
    assert response.status_code == 200
    # A new worker carries on from the checkpoint: it isn't asked to research again.
    assert await service.work(*AFTER_APPROVAL) == "completed"

    [email] = await service.sql("SELECT * FROM outbox")
    assert (email["recipient"], email["body"]) == ("dana@example.com", SENT_BODY)
    run = await service.get(f"/runs/{run_id}")
    assert run["status"] == "completed"
    assert run["output"]["citations"][0]["source"] == "expenses.md"
    assert run["tokens"] == 1000
    assert float(run["cost_usd"]) == pytest.approx(0.01)
    [decided] = [step for step in run["steps"] if step["type"] == "approval"]
    assert (decided["payload"]["status"], decided["payload"]["by"]) == ("approved", "demo")
    assert await service.get("/approvals") == []
    memory = await service.get("/memory")
    assert memory["preferences"] == {"reply_length": "short"}
    assert len(memory["notes"]) == 1


async def test_a_user_sees_and_deletes_only_their_own(service):
    run_id, approval = await _until_approval(service)
    await service.api.post(f"/approvals/{approval['id']}", json={"decision": "approve"})
    await service.work(*AFTER_APPROVAL)
    [note] = (await service.get("/memory"))["notes"]
    assert [run["id"] for run in await service.get("/runs")] == [run_id]

    stranger = signed_in("someone")
    assert await service.get("/runs", headers=stranger) == []
    paths = ["/memory/preferences/reply_length", f"/memory/notes/{note['id']}"]
    for headers, status in ((stranger, 404), ({}, 204), ({}, 404)):
        for path in paths:
            assert (await service.api.delete(path, headers=headers)).status_code == status
    assert await service.get("/memory") == {"preferences": {}, "notes": []}


async def test_a_request_without_a_valid_token_gets_nothing(service):
    _, approval = await _until_approval(service)
    unsigned = jwt.encode({"sub": "demo", "aud": "agents", "exp": time.time() + 60}, None, "none")
    for headers in (
        {"Authorization": ""},
        {"Authorization": "", "X-User-Id": "demo"},
        {"Authorization": f"Bearer {unsigned}"},
        signed_in("demo", secret="another-long-random-value-for-tests"),
        signed_in("demo", exp=time.time() - 60),
        signed_in("demo", aud="gateway"),
    ):
        for path in ("/runs", "/approvals", "/memory", f"/runs/{approval['run_id']}"):
            assert (await service.api.get(path, headers=headers)).status_code == 401
        for path in ("/runs", f"/approvals/{approval['id']}"):
            body = {"message": "Hi", "decision": "approve"}
            response = await service.api.post(path, json=body, headers=headers)
            assert response.status_code == 401
        for path in ("/memory/preferences/x", "/memory/notes/x"):
            assert (await service.api.delete(path, headers=headers)).status_code == 401
    assert (await service.api.get("/health", headers={"Authorization": ""})).status_code == 200


async def test_without_a_secret_everyone_is_the_demo_user(database_url, search):
    settings = Settings(database_url=database_url)
    service = Service(database_url, search, FakeNotes())
    app = create_app(settings, service.enqueue, service.notes)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://agents") as api,
    ):
        await api.post("/runs", json={"message": "Hi"}, headers={"X-User-Id": "someone"})
    assert [row["user_id"] for row in await service.sql("SELECT user_id FROM runs")] == ["demo"]


def test_a_short_secret_is_refused():
    with pytest.raises(ValueError, match="32"):
        Settings.from_env({"AUTH_SECRET": "short"})


async def test_a_rejection_stops_the_action_and_is_recorded(service):
    run_id, approval = await _until_approval(service)
    body = {"decision": "reject", "note": "Not now"}
    await service.api.post(f"/approvals/{approval['id']}", json=body)
    assert await service.work(says("nothing")) == "rejected"
    assert await service.sql("SELECT * FROM outbox") == []
    [row] = await service.sql("SELECT * FROM approvals")
    assert (row["status"], row["note"], row["decided_by"]) == ("rejected", "Not now", "demo")
    assert row["started_at"] is None
    assert "Not now" in (await service.get(f"/runs/{run_id}"))["output"]["answer"]


async def test_an_approval_is_decided_once_and_only_by_its_user(service):
    _, approval = await _until_approval(service)
    url = f"/approvals/{approval['id']}"
    stranger = signed_in("someone")
    assert await service.get("/approvals", headers=stranger) == []
    response = await service.api.post(url, json={"decision": "approve"}, headers=stranger)
    assert response.status_code == 404
    assert (await service.api.post(url, json={"decision": "approve"})).status_code == 200
    assert (await service.api.post(url, json={"decision": "reject"})).status_code == 409


async def test_an_edit_is_checked_before_it_counts(service):
    _, approval = await _until_approval(service)
    url = f"/approvals/{approval['id']}"
    for args in ({"to": "evil@attacker.net"}, {"body": ""}, {"cc": "x@example.com"}):
        response = await service.api.post(url, json={"decision": "edit", "args": args})
        assert response.status_code == 400
    response = await service.api.post(url, json={"decision": "edit", "args": {"body": "Short."}})
    assert response.status_code == 200
    await service.work(*AFTER_APPROVAL)
    [email] = await service.sql("SELECT * FROM outbox")
    assert (email["recipient"], email["body"]) == ("dana@example.com", "Short.")


async def test_a_delivery_too_many_changes_nothing(service):
    run_id, approval = await _until_approval(service)
    service.queue.append(UUID(run_id))
    assert await service.work() == "waiting"  # the model isn't asked anything
    await service.api.post(f"/approvals/{approval['id']}", json={"decision": "approve"})
    service.queue.append(UUID(run_id))
    assert await service.work(*AFTER_APPROVAL) == "completed"
    assert await service.work() == "completed"
    assert len(await service.sql("SELECT * FROM outbox")) == 1


class OutOfQuota(ScriptedModel):
    async def chat(self, messages, tools):
        if not self.replies:
            raise GatewayError("LLM gateway: slow down")
        return await super().chat(messages, tools)


async def replayed(service, run_id):
    async with open_store(service.settings) as (_, store):
        run = await store.run(UUID(run_id))
        return run, await replay(run, await store.steps(UUID(run_id)), service.settings)


@pytest.mark.parametrize("calls_before", [2, 3])  # inside a node, and between two nodes
async def test_a_failed_run_carries_on_where_it_stopped(service, calls_before):
    run_id = await service.start()
    assert await service.work(model=OutOfQuota(*UNTIL_APPROVAL[:calls_before])) == "failed"
    assert (await service.get(f"/runs/{run_id}"))["error"] == "LLM gateway: slow down"
    service.queue.append(UUID(run_id))
    # The supervisor's finished turn isn't repeated. The researcher's half-done one is.
    left = UNTIL_APPROVAL[1:] if calls_before == 2 else UNTIL_APPROVAL[3:]
    assert await service.work(*left) == "waiting"
    [approval] = await service.get("/approvals")
    await service.api.post(f"/approvals/{approval['id']}", json={"decision": "approve"})
    assert await service.work(*AFTER_APPROVAL) == "completed"
    run, output = await replayed(service, run_id)
    assert output == run["output"]


async def test_a_result_that_was_not_saved_is_not_worked_out_again(service):
    run_id = await service.start("Hello")
    await service.work(says("Hi!"), says("nothing"))
    await service.sql("UPDATE runs SET status = 'running', output = NULL")
    service.queue.append(UUID(run_id))
    assert await service.work() == "completed"
    assert (await service.get(f"/runs/{run_id}"))["output"]["answer"] == "Hi!"


async def test_limits_count_across_workers(service):
    _, approval = await _until_approval(service)
    await service.api.post(f"/approvals/{approval['id']}", json={"decision": "approve"})
    assert await service.work(*AFTER_APPROVAL, tokens=800) == "stopped"


async def test_a_run_can_be_replayed_from_its_audit_trail(service):
    run_id, approval = await _until_approval(service)
    body = {"decision": "edit", "args": {"body": "Short."}}
    await service.api.post(f"/approvals/{approval['id']}", json=body)
    await service.work(*AFTER_APPROVAL)
    run, output = await replayed(service, run_id)
    assert output == run["output"]
    # A trail that was tampered with doesn't pass.
    async with open_store(service.settings) as (_, store):
        steps = await store.steps(UUID(run_id))
    search_step = next(s for s in steps if s["payload_json"].get("tool") == "rag_search")
    search_step["payload_json"]["result"]["answer"] = "$900 a night [1]."
    with pytest.raises(Mismatch):
        await replay(run, steps, service.settings)


async def test_bad_requests(service):
    assert (await service.api.post("/runs", json={"message": "  "})).status_code == 422
    unknown = "00000000-0000-0000-0000-000000000000"
    assert (await service.api.get(f"/runs/{unknown}")).status_code == 404
    response = await service.api.post(f"/approvals/{unknown}", json={"decision": "approve"})
    assert response.status_code == 404


async def test_seeded_tickets_can_be_read(service):
    run_id = await service.start("What is ticket 1002 about?")
    await service.work(
        calls(("research", {"questions": ["Ticket 1002"]})),
        calls(("ticket_lookup", {"ticket_id": 1002})),
        says("A lost receipt."),
        calls(("finish", {"answer": "A lost receipt."})),
        says("nothing"),
    )
    run = await service.get(f"/runs/{run_id}")
    lookup = next(s for s in run["steps"] if s["payload"].get("tool") == "ticket_lookup")
    assert lookup["payload"]["result"]["requester"] == "lee@example.com"


# --- one person's share ---


async def test_one_person_cant_fill_the_queue_or_use_up_the_day(service):
    service.app.state.shares = (4, 2)
    statuses = [
        (await service.api.post("/runs", json={"message": "Hi"})).status_code for _ in "123"
    ]
    assert statuses == [202, 202, 429]
    # Somebody else isn't held up.
    other = await service.api.post("/runs", json={"message": "Hi"}, headers=signed_in("other"))
    assert other.status_code == 202
    await service.sql("UPDATE runs SET status = 'completed'")
    for expected in (202, 202, 429):
        await service.sql("UPDATE runs SET status = 'completed'")
        reply = await service.api.post("/runs", json={"message": "Hi"})
        assert reply.status_code == expected
    assert "daily limit for tasks" in reply.json()["detail"]
    await service.sql("UPDATE runs SET created_at = now() - interval '25 hours'")
    await service.start()


async def test_two_requests_at_once_cant_both_take_the_last_place(service):
    service.app.state.shares = (0, 1)
    sent = [service.api.post("/runs", json={"message": "Hi"}) for _ in range(4)]
    replies = await asyncio.gather(*sent)
    assert sorted(reply.status_code for reply in replies) == [202, 429, 429, 429]


async def test_values_that_postgres_cant_store_are_refused(service):
    reply = await service.api.post("/runs", json={"message": "Hi\0"})
    assert reply.status_code == 422
    huge = calls(("research", {"questions": ["Ticket?"]}))
    lookup = calls(("ticket_lookup", {"ticket_id": 10**20}))
    await service.start()
    done = calls(("finish", {"answer": "There is no such ticket."}))
    assert await service.work(huge, lookup, says("No."), done, says("nothing")) == "completed"
