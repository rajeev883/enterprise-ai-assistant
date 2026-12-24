"""Tools for writing a draft and checking it."""

import re
from typing import Any

from pydantic import Field

from app.run import Run
from app.tools.base import Arguments, Tool

_CITATIONS = re.compile(r"(?<!\s)\s*\[\d+(?:\s*,\s*\d+)*\]")
_PLACEHOLDER = re.compile(
    r"\[(?:your|my|name|company|insert|date|title|contact|customer|recipient)\b[^\]]*\]",
    re.IGNORECASE,
)
_SECRET = re.compile(r"\b(?:gw_|gsk_|sk-|AIza|ghp_)[\w-]{8,}")
_CARD = re.compile(r"\b(?:\d[ -]?){13,16}\b")


class Draft(Arguments):
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=10_000, description="The whole email")


class Nothing(Arguments):
    pass


class Text(Arguments):
    text: str


async def _draft_email(draft: Draft, run: Run) -> dict[str, Any]:
    # Citations mean something to the employee, not to whoever gets the email.
    run.draft = {
        "subject": _CITATIONS.sub("", draft.subject),
        "body": _CITATIONS.sub("", draft.body),
    }
    return {"saved": True}


async def _style_lookup(_: Nothing, run: Run) -> dict[str, Any]:
    return {"preferences": run.preferences}


async def _policy_check(arguments: Text, _: Run) -> dict[str, Any]:
    text = arguments.text
    problems = []
    if found := _PLACEHOLDER.search(text):
        problems.append(f"A placeholder was left in: {found[0]}")
    if _SECRET.search(text):
        problems.append("It contains what looks like an API key")
    if _CARD.search(text):
        problems.append("It contains what looks like a payment card number")
    return {"passed": not problems, "problems": problems}


DRAFT_EMAIL = Tool("draft_email", "Save the email you wrote", Draft, _draft_email)
STYLE_LOOKUP = Tool(
    "style_lookup", "What the employee prefers in things written for them", Nothing, _style_lookup
)
POLICY_CHECK = Tool("policy_check", "Check a text against fixed rules", Text, _policy_check)
