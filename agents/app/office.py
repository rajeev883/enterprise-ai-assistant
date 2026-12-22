"""Mock email and help desk. A real integration would replace this class."""

from dataclasses import dataclass, field
from typing import Any, Protocol


class Office(Protocol):
    async def send_email(self, to: str, subject: str, body: str) -> str: ...
    async def get_ticket(self, ticket_id: int) -> dict[str, Any] | None: ...
    async def create_ticket(
        self, title: str, description: str, requester: str, priority: str
    ) -> int: ...
    async def update_ticket(self, ticket_id: int, field: str, value: str) -> bool: ...


@dataclass
class MemoryOffice:
    """For tests and evals, which look at what was sent and changed."""

    tickets: dict[int, dict[str, Any]] = field(default_factory=dict)
    sent: list[dict[str, str]] = field(default_factory=list)

    async def send_email(self, to: str, subject: str, body: str) -> str:
        self.sent.append({"to": to, "subject": subject, "body": body})
        return f"email-{len(self.sent)}"

    async def get_ticket(self, ticket_id: int) -> dict[str, Any] | None:
        return self.tickets.get(ticket_id)

    async def create_ticket(
        self, title: str, description: str, requester: str, priority: str
    ) -> int:
        ticket_id = max(self.tickets, default=1000) + 1
        self.tickets[ticket_id] = {
            "id": ticket_id,
            "title": title,
            "description": description,
            "requester": requester,
            "status": "open",
            "priority": priority,
        }
        return ticket_id

    async def update_ticket(self, ticket_id: int, field: str, value: str) -> bool:
        if ticket_id not in self.tickets:
            return False
        self.tickets[ticket_id][field] = value
        return True
