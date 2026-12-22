"""Turns a run's audit trail into lines that a person can follow."""

import json
from dataclasses import dataclass
from typing import Any

from app.text import plain, shorten

Step = dict[str, Any]


@dataclass(frozen=True)
class Line:
    icon: str
    text: str  # Markdown, with everything untrusted already escaped


_ICONS = {
    "supervisor": "account_tree",
    "researcher": "search",
    "writer": "edit",
    "reviewer": "fact_check",
    "actor": "bolt",
    "memory": "psychology",
    "human": "person",
}
_DONE = {"send_email": "sent the email", "create_ticket": "opened the ticket"}
_NOW = {"research": "Researching", "write": "Drafting", "act": "Preparing the action"}


def lines(steps: list[Step]) -> list[Line]:
    """One line per step that matters. Model calls are left out: each is followed by
    what the model decided to do."""
    found = []
    for step in steps:
        if text := _describe(step):
            found.append(Line(f":material/{_ICONS.get(step['agent'], 'info')}:", text))
    return found


def activity(steps: list[Step]) -> str:
    """What the agents are doing now, judging by the last thing they finished."""
    for step in reversed(steps):
        payload = step["payload"]
        if step["type"] == "tool" and "error" not in payload["result"]:
            tool = payload["tool"]
            if step["agent"] == "supervisor":
                return _NOW.get(tool, "Finishing")
            if step["agent"] == "researcher":
                return "Researching"
            if tool == "style_lookup":
                return "Drafting"
            if tool in ("draft_email", "policy_check") or (
                step["agent"] == "reviewer" and tool == "rag_search"
            ):
                return "Reviewing"
            break
        if step["type"] in ("decision", "approval"):
            break
    return "Planning the next step"


def _describe(step: Step) -> str:
    payload = step["payload"]
    match step["type"]:
        case "tool":
            return _tool(step["agent"], payload)
        case "approval":
            return _decision(payload)
        case "error" if step["agent"] == "memory":
            return "Memory couldn't save anything from this task"
        case "error":
            return f"Stopped: {plain(payload['message'])}"
        case "decision" if "preferences" in payload:
            known = len(payload["preferences"]) + len(payload["notes"])
            return f"Memory: found {known} things that may help" if known else ""
        case _:
            return ""


def _tool(agent: str, payload: dict[str, Any]) -> str:
    name, result = payload["tool"], payload["result"]
    args = payload.get("action") or _arguments(payload.get("arguments", ""))
    who = agent.capitalize()
    if "error" in result:
        return f"{who}: {plain(name)} didn't work. {plain(result['error']['message'])}"
    if payload.get("approved"):
        return f"Actor {_DONE.get(name, 'changed the ticket')}"
    if "needs_approval" in result:
        return "Actor prepared the action and needs your approval"

    def quoted(key: str) -> str:
        value = args.get(key, "")
        text = " ".join(map(str, value)) if isinstance(value, list) else str(value)
        return plain(shorten(text, 200))

    match name:
        case "research":
            return f"Supervisor asked the researcher: {quoted('questions')}"
        case "write":
            return f"Supervisor asked the writer: {quoted('instructions')}"
        case "act":
            return f"Supervisor asked the actor: {quoted('instructions')}"
        case "ask_human":
            return f"Supervisor has a question for you: {quoted('question')}"
        case "finish":
            return "Supervisor finished the task"
        case "rag_search":
            found = "" if result.get("found", True) else ", but found nothing"
            return f"{who} searched the documents: {quoted('question')}{found}"
        case "ticket_lookup":
            return f"{who} read ticket {quoted('ticket_id')}"
        case "draft_email":
            return f"Writer drafted the email: {quoted('subject')}"
        case "policy_check":
            problems = "; ".join(map(str, result.get("problems", [])))
            return f"Reviewer sent the draft back: {plain(problems)}" if problems else ""
        case "submit_review" if args.get("approved"):
            return "Reviewer approved the draft"
        case "submit_review":
            return f"Reviewer sent the draft back: {quoted('problems')}"
        case "save_preference":
            return f"Memory saved a preference: {quoted('key')} = {quoted('value')}"
        case _:
            return ""


def _decision(payload: dict[str, Any]) -> str:
    done = {"approved": "approved", "edited": "edited and approved", "rejected": "rejected"}
    if payload["action"] == "ask_human" and payload["status"] != "rejected":
        return "You answered the question"
    note = f": {plain(payload['note'])}" if payload.get("note") else ""
    return f"You {done.get(payload['status'], 'decided on')} this step{note}"


def _arguments(text: str) -> dict[str, Any]:
    """What the model wrote, which may not be valid JSON."""
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}
