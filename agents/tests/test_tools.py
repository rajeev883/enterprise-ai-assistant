import json

import pytest
from conftest import ScriptedModel, make_run

from app.office import MemoryOffice
from app.tools.base import ToolError
from app.tools.office import create_ticket, send_email, update_record
from app.tools.writing import DRAFT_EMAIL, POLICY_CHECK

ALLOWED = ("example.com", "boss@partner.org")


@pytest.mark.parametrize(
    ("address", "kind"),
    [
        ("dana@example.com", None),
        ("Dana@Example.com", None),
        ("boss@partner.org", None),
        ("other@partner.org", "not_allowed"),
        ("dana@example.com.evil.net", "not_allowed"),
        ("dana@example.com, evil@attacker.net", "invalid_arguments"),
        ("dana@example.com\nBcc: evil@attacker.net", "invalid_arguments"),
        ("dana", "invalid_arguments"),
    ],
)
async def test_send_email_only_proposes_and_only_to_allowed_addresses(address, kind):
    office = MemoryOffice()
    run = make_run(ScriptedModel())
    run.draft = {"subject": "Hi", "body": "Hello"}
    result = await run.use("actor", send_email(office, ALLOWED), json.dumps({"to": address}))
    if kind:
        assert result["error"]["type"] == kind
    else:
        assert result == {"needs_approval": {"to": address, "subject": "Hi", "body": "Hello"}}
    assert office.sent == []


async def test_there_must_be_a_draft_to_send():
    tool = send_email(MemoryOffice(), ALLOWED)
    result = await make_run(ScriptedModel()).use("actor", tool, '{"to": "dana@example.com"}')
    assert result["error"]["type"] == "no_draft"


async def test_an_approved_action_is_checked_again():
    office = MemoryOffice()
    run = make_run(ScriptedModel())
    email = {"to": "evil@attacker.net", "subject": "Hi", "body": "Hello"}
    result = await run.perform(send_email(office, ALLOWED), email)
    assert result["error"]["type"] == "not_allowed"
    assert office.sent == []


async def test_create_and_update_a_ticket():
    office = MemoryOffice()
    run = make_run(ScriptedModel())
    ticket = {"title": "Broken door", "description": "It squeaks", "priority": "low"}
    result = await run.perform(create_ticket(office), ticket)
    change = {"record_id": result["ticket_id"], "field": "priority", "value": "high"}
    await run.perform(update_record(office), change)
    assert office.tickets[result["ticket_id"]]["priority"] == "high"
    with pytest.raises(ToolError, match="can't be"):
        update_record(office).validate_action(change | {"value": "closed"})


async def test_citations_are_taken_out_of_an_email():
    run = make_run(ScriptedModel())
    draft = {"subject": "Limit [1]", "body": "It is $300 [1][2]. Ask [Finance](x) [3, 4]!"}
    await run.use("writer", DRAFT_EMAIL, json.dumps(draft))
    assert run.draft == {"subject": "Limit", "body": "It is $300. Ask [Finance](x)!"}


@pytest.mark.parametrize(
    ("text", "passed"),
    [
        ("Hi Dana, the limit is $300. Ticket 1001 is closed.", True),
        ("Dear [Customer Name],", False),
        ("Use the key gw_abcdefgh12345", False),
        ("My card is 4111 1111 1111 1111", False),
    ],
)
async def test_policy_check(text, passed):
    result = await make_run(ScriptedModel()).use("r", POLICY_CHECK, json.dumps({"text": text}))
    assert result["passed"] is passed
