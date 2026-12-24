"""Tools for email and tickets. Those that change something need a person's approval."""

import re
from collections.abc import Sequence
from typing import Any, Literal

from pydantic import Field

from app.office import Office
from app.run import Run
from app.tools.base import Arguments, Tool, ToolError

_LAST_ID = 2**31 - 1  # of an integer in Postgres

Priority = Literal["low", "normal", "high"]


class TicketId(Arguments):
    ticket_id: int = Field(ge=1, le=_LAST_ID, description="For example 1001")


class Recipient(Arguments):
    to: str = Field(description="One email address, taken from the request or a ticket")


class Email(Arguments):
    to: str
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=10_000)


class NewTicket(Arguments):
    title: str = Field(min_length=3, max_length=200)
    description: str = Field(min_length=3, max_length=5000)
    priority: Priority = "normal"


class RecordChange(Arguments):
    record_id: int = Field(ge=1, le=_LAST_ID, description="A ticket's number")
    field: Literal["status", "priority"]
    value: Literal["open", "pending", "closed", "low", "normal", "high"]


def ticket_lookup(office: Office) -> Tool[TicketId]:
    async def run(arguments: TicketId, _: Run) -> dict[str, Any]:
        ticket = await office.get_ticket(arguments.ticket_id)
        if ticket is None:
            raise ToolError(f"There is no ticket {arguments.ticket_id}", "not_found")
        return ticket

    return Tool("ticket_lookup", "Read a help desk ticket by its number", TicketId, run)


def send_email(office: Office, allowed: Sequence[str]) -> Tool[Recipient]:
    """`allowed` lists addresses and domains. The model only names the recipient: the
    text is always the draft that was reviewed, not one it types again."""

    def check(email: Arguments) -> None:
        assert isinstance(email, Email)
        if not re.fullmatch(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+", email.to):
            raise ToolError(f"'{email.to}' is not one email address", "invalid_arguments")
        address = email.to.lower()
        if address not in allowed and address.rpartition("@")[2] not in allowed:
            raise ToolError(
                f"{email.to} is not on the list of allowed recipients. Don't try another address",
                "not_allowed",
            )

    def prepare(arguments: Recipient, run: Run) -> dict[str, Any]:
        if run.draft is None:
            raise ToolError("There is no draft to send yet", "no_draft")
        return {"to": arguments.to, "subject": run.draft["subject"], "body": run.draft["body"]}

    async def run(email: Arguments, _: Run) -> dict[str, Any]:
        assert isinstance(email, Email)
        return {"sent": await office.send_email(email.to, email.subject, email.body)}

    return Tool(
        "send_email",
        "Send the current draft to one person",
        Recipient,
        run,
        risk="high",
        action=Email,
        prepare=prepare,
        check=check,
    )


def create_ticket(office: Office) -> Tool[NewTicket]:
    async def run(new: NewTicket, run: Run) -> dict[str, Any]:
        ticket_id = await office.create_ticket(
            new.title, new.description, run.user_id, new.priority
        )
        return {"ticket_id": ticket_id}

    return Tool("create_ticket", "Open a help desk ticket", NewTicket, run, risk="high")


def update_record(office: Office) -> Tool[RecordChange]:
    def check(change: Arguments) -> None:
        assert isinstance(change, RecordChange)
        is_status = change.value in ("open", "pending", "closed")
        if is_status != (change.field == "status"):
            raise ToolError(
                f"{change.field} can't be '{change.value}'. Status is open, pending or closed, "
                "priority is low, normal or high",
                "invalid_arguments",
            )

    async def run(change: RecordChange, _: Run) -> dict[str, Any]:
        if not await office.update_ticket(change.record_id, change.field, change.value):
            raise ToolError(f"There is no ticket {change.record_id}", "not_found")
        return {"updated": change.record_id, change.field: change.value}

    return Tool(
        "update_record",
        "Change a ticket's status or priority",
        RecordChange,
        run,
        risk="high",
        check=check,
    )
