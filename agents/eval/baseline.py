"""The baseline: one agent with one prompt and all the tools, in one conversation."""

from typing import Any

from app.graph import Team
from app.loop import run_agent
from app.run import Run
from app.tools.base import Tool
from app.tools.writing import DRAFT_EMAIL

PROMPT = """\
You help an employee with a request. Use the tools you need, then reply with the final answer.

- Look up every company rule with rag_search and every ticket with ticket_lookup before you \
answer or write.
- State only facts from the company's documents or tickets, never from your own knowledge, and \
keep their [n] citations in your answer. If the documents don't have a fact, say so.
- To send an email, save it with draft_email first, then call send_email. Emails must be ready to \
send, brief, plain and friendly, without placeholders such as [Name].
- Send emails, open tickets or change them only if the employee asked for it. Do everything they \
asked for, and never claim an action that didn't succeed.
- Follow the employee's preferences."""


async def single_agent(run: Run, team: Team) -> dict[str, Any]:
    run.preferences = await team.preferences.preferences(run.user_id)
    tools: list[Tool[Any]] = [*team.research, DRAFT_EMAIL, *team.actions]
    task = f"Request:\n{run.request}\n\nPreferences: {run.preferences or 'none known'}"
    outcome = await run_agent(run, "assistant", PROMPT, task, tools, max_turns=12)
    return {"answer": outcome.text, "draft": run.draft}
