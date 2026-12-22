"""One task of the agents: its steps while they happen, then its result."""

from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import streamlit as st

from app import services, steps
from app.approval_card import show_approval
from app.services import Problem
from app.text import plain, show_answer, show_problem

Phase = Literal["working", "approval", "paused", "completed", "rejected", "stopped", "failed"]

_POLL_SECONDS = {"working": 2, "paused": 15}
# The worker waits up to 4 minutes before it tries a failed run again.
_RETRY_WINDOW = timedelta(minutes=5)
_SLOW = timedelta(seconds=25)


def show_run(run_id: str) -> None:
    try:
        run = services.run(run_id)
        approval = _pending(run)
    except Problem as problem:
        show_problem(problem)
        return
    phase = _phase(run, approval is not None)
    # Only this part is drawn again while the agents work. Drawing the whole page again
    # every 2 seconds would throw away what the person is typing.
    st.fragment(_progress, run_every=_POLL_SECONDS.get(phase))(run_id, phase)
    if approval:
        show_approval(approval)
    elif phase not in _POLL_SECONDS:
        _result(run, phase)


def _progress(run_id: str, shown: Phase) -> None:
    try:
        run = services.run(run_id)
        phase = _phase(run, _pending(run) is not None)
    except Problem as problem:
        show_problem(problem)
        return
    if phase != shown:
        st.rerun()
    label, state = _heading(run, phase)
    with st.status(label, state=state, expanded=phase == "working"):
        for line in steps.lines(run["steps"]):
            st.markdown(f"{line.icon} {line.text}")
        if phase == "working" and _age(run) > _SLOW:
            st.caption(
                "Waiting for the AI model. Free plans allow only a few requests a minute, "
                "so a pause is normal."
            )
    if phase == "paused":
        show_problem(services.explain(run["error"] or "The task failed"))
        st.caption(
            "The task tries again by itself after 1, 2 and 4 minutes, and carries on where "
            "it stopped."
        )


def _pending(run: dict[str, Any]) -> dict[str, Any] | None:
    if run["status"] != "waiting":
        return None
    return next((a for a in services.approvals() if a["run_id"] == run["id"]), None)


def _phase(run: dict[str, Any], has_approval: bool) -> Phase:
    status = run["status"]
    if has_approval:
        return "approval"
    # "waiting" without an approval: it was just decided, and the worker isn't there yet.
    if status in ("queued", "running", "waiting"):
        return "working"
    if status == "failed":
        return "paused" if _age(run) < _RETRY_WINDOW else "failed"
    ended: Phase = status
    return ended


def _age(run: dict[str, Any]) -> timedelta:
    return datetime.now(UTC) - datetime.fromisoformat(run["updated_at"])


def _heading(
    run: dict[str, Any], phase: Phase
) -> tuple[str, Literal["running", "complete", "error"]]:
    match phase:
        case "working":
            waiting = run["status"] == "queued" and not run["steps"]
            return ("Waiting to start" if waiting else steps.activity(run["steps"])), "running"
        case "approval":
            return "Your decision is needed", "complete"
        case "paused":
            return "Paused", "error"
        case "completed":
            return "Done", "complete"
        case "rejected":
            return "You rejected this", "complete"
        case "stopped":
            return "Stopped at a limit", "error"
        case "failed":
            return "Failed", "error"


def _result(run: dict[str, Any], phase: Phase) -> None:
    if phase in ("stopped", "failed"):
        show_problem(services.explain(run["error"] or "The task failed"))
    elif output := run["output"]:
        show_answer(output["answer"], output["citations"])
        sent = any(
            action["action"] == "send_email" and "sent" in action["result"]
            for action in output["actions"]
            if isinstance(action["result"], dict)
        )
        if output["draft"] and not sent:
            with st.expander("The draft, which was not sent", icon=":material/draft:"):
                st.caption("Subject")
                st.text(output["draft"]["subject"])
                st.caption("Body")
                st.text(output["draft"]["body"])
    cost = plain(f"${float(run['cost_usd']):.4f}")
    st.caption(f"{run['tokens']:,} tokens, {cost} at list prices")
