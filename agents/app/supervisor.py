"""A supervisor loop written by hand. The supervisor plans and delegates, and the
researcher finds facts. LangGraph takes this over once there are more workers."""

from typing import Any

from pydantic import Field

from app.loop import run_agent
from app.run import LimitReached, Run, as_data
from app.tools.base import Arguments, Tool

SUPERVISOR = """\
You lead a small team that helps an employee with their request. You see the request and what the \
team has done so far. Choose the next step by calling exactly one tool.

- research: have the researcher look up facts in the company's documents.
- finish: give the employee the final answer.

Answer only from the findings, never from your own knowledge. Keep the [n] citations after the \
facts they support. If the documents don't have the answer, say so and don't search for the same \
thing again."""

RESEARCHER = """\
You find facts in the company's documents for a colleague. Call rag_search once for each question \
you were given, in its own words. Search again only if a question is still open. Then reply with \
the facts you found, each with its [n] citations, and say what the documents don't cover. Never \
add facts of your own."""


class Research(Arguments):
    questions: list[str] = Field(
        min_length=1,
        max_length=4,
        description="One question per fact, keeping the details and wording of the request",
    )


class Finish(Arguments):
    answer: str = Field(description="The final answer for the employee")


async def _choose(arguments: Arguments, _: Run) -> dict[str, Any]:
    return {"ok": True}  # choosing is all these tools do; the loop below acts on it


CHOICES: list[Tool[Any]] = [
    Tool("research", "Have the researcher look up facts", Research, _choose),
    Tool("finish", "Give the final answer", Finish, _choose),
]


async def supervise(run: Run, researcher_tools: list[Tool[Any]]) -> str:
    findings: list[dict[str, str]] = []
    for _ in range(run.limits.supervisor_turns):
        task = f"Request:\n{run.request}\n\nFindings so far:\n"
        task += as_data("researcher", findings) if findings else "none"
        step = await run_agent(
            run,
            "supervisor",
            SUPERVISOR,
            task,
            CHOICES,
            ends_with=frozenset({"research", "finish"}),
        )
        if not step.used:
            return step.text  # it answered in plain text instead of calling finish
        name, arguments, _result = step.used[0]
        if name == "finish":
            return str(arguments["answer"])
        questions = "\n".join(f"- {question}" for question in arguments["questions"])
        found = await run_agent(run, "researcher", RESEARCHER, questions, researcher_tools)
        findings.append({"questions": questions, "found": found.text})
    raise LimitReached(f"No answer after {run.limits.supervisor_turns} supervisor turns")
