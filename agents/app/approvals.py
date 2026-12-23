"""The human side of an approval: approve, edit or reject, exactly once.

pending -> approved | edited | rejected
"""

from collections.abc import Mapping
from typing import Any, Literal
from uuid import UUID

from pydantic import Field

from app import telemetry
from app.store import Row, Store
from app.tools.base import Arguments, Tool, ToolError
from app.tools.writing import Draft

Decision = Literal["approve", "edit", "reject"]
_STATUS = {"approve": "approved", "edit": "edited", "reject": "rejected"}


class NotFound(Exception):
    pass


class AlreadyDecided(Exception):
    pass


class HumanAnswer(Arguments):
    question: str
    answer: str = Field(default="", max_length=2000)


async def decide(
    store: Store,
    actions: Mapping[str, Tool[Any]],
    approval_id: UUID,
    user_id: str,
    decision: Decision,
    args: dict[str, Any] | None,
    note: str,
) -> UUID:
    """Save the decision and return the run to resume. Raises ToolError if the edited
    action isn't valid, so the person can correct it before anything happens."""
    approval = await store.approval(approval_id, user_id)
    if approval is None:
        raise NotFound(approval_id)
    final = approval["args_json"]
    if decision == "edit":
        final = _validated(actions, approval, final | (args or {}))
    if not await store.decide(approval_id, _STATUS[decision], final, note, user_id):
        raise AlreadyDecided(approval_id)
    telemetry.decided(_STATUS[decision], approval["created_at"])
    run_id: UUID = approval["run_id"]
    return run_id


def _validated(
    actions: Mapping[str, Tool[Any]], approval: Row, args: dict[str, Any]
) -> dict[str, Any]:
    kinds: dict[str, type[Arguments]] = {"use_draft": Draft, "ask_human": HumanAnswer}
    name = approval["action"]
    if name in kinds:
        try:
            return kinds[name].model_validate(args).model_dump()
        except ValueError as exc:
            raise ToolError(str(exc), "invalid_arguments") from exc
    return actions[name].validate_action(args).model_dump()
