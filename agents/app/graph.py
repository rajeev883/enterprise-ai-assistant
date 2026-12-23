"""The supervisor and its workers as a LangGraph state graph.

LangGraph saves the state after every node. A run can therefore stop for a person's
approval, or be cut off by a restart, and carry on from its last finished node.

    recall -> supervisor -> researcher -> supervisor
                         -> writer -> reviewer -> supervisor, or back to the writer
                         -> actor -> approval -> execute -> supervisor
                         -> remember -> end
"""

import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from langgraph.types import interrupt
from pydantic import Field

from app import prompts, tracing
from app.gateway import GatewayError
from app.loop import run_agent
from app.memory import Notes, Preferences, note_for, save_preference
from app.run import LimitReached, Run, as_data
from app.tools.base import Arguments, Tool
from app.tools.writing import DRAFT_EMAIL, POLICY_CHECK, STYLE_LOOKUP

logger = logging.getLogger("agents")

MAX_REJECTIONS = 2  # then a person decides about the draft
# After this many, the supervisor isn't offered the choice any more. Small models
# otherwise keep asking what was already answered until the run hits its limit.
MAX_QUESTIONS = 1
MAX_RESEARCH = 3


class State(TypedDict, total=False):
    """Everything a run knows. Plain JSON, because it is saved after every node."""

    preferences: dict[str, str]
    notes: list[str]
    sources: list[dict[str, Any]]
    findings: list[dict[str, Any]]
    draft: dict[str, str] | None
    review: dict[str, Any] | None  # the last verdict on the draft
    rejections: int
    turns: int
    instructions: str  # from the supervisor to the next worker
    pending: dict[str, Any] | None  # an action waiting for a person
    decision: dict[str, Any] | None
    done: list[dict[str, Any]]  # actions taken, with their results
    guidance: list[str]  # what a person answered
    next: str
    output: dict[str, Any]


@dataclass(frozen=True)
class Team:
    """The workers' tools and memory."""

    research: list[Tool[Any]]
    actions: list[Tool[Any]]
    preferences: Preferences
    notes: Notes


@dataclass(frozen=True)
class Context:
    """What nodes need but must not be saved with the state."""

    run: Run
    team: Team


# --- what the supervisor and the reviewer can decide ---


class Research(Arguments):
    questions: list[str] = Field(
        min_length=1,
        max_length=4,
        description="One question per fact, keeping the details and wording of the request",
    )


class Instructions(Arguments):
    instructions: str = Field(description="What to do, with every detail the worker needs")


class Question(Arguments):
    question: str


class Answer(Arguments):
    answer: str = Field(description="The final answer for the employee")


class Verdict(Arguments):
    approved: bool
    problems: list[str] = Field(default=[], description="What has to change, if not approved")


async def _choose(_: Arguments, __: Run) -> dict[str, Any]:
    return {"ok": True}  # choosing is all these tools do; the graph acts on it


CHOICES: list[Tool[Any]] = [
    Tool("research", "Have the researcher look up facts or a ticket", Research, _choose),
    Tool("write", "Have the writer draft an email", Instructions, _choose),
    Tool("act", "Have the actor send the draft or change a ticket", Instructions, _choose),
    Tool("ask_human", "Ask the employee a question", Question, _choose),
    Tool("finish", "Give the final answer", Answer, _choose),
]
SUBMIT_REVIEW = Tool("submit_review", "Give your verdict on the draft", Verdict, _choose)
_NEXT = {
    "research": "researcher",
    "write": "writer",
    "act": "actor",
    "ask_human": "approval",
    "finish": "remember",
}


# --- nodes ---


def _enter(state: State, runtime: Runtime[Context]) -> tuple[Run, Team]:
    """Give the run the parts of the saved state that tools read."""
    run = runtime.context.run
    run.sources = list(state.get("sources", []))
    run.draft = state.get("draft")
    run.preferences = state.get("preferences", {})
    return run, runtime.context.team


async def recall(state: State, runtime: Runtime[Context]) -> State:
    run, team = _enter(state, runtime)
    preferences = await team.preferences.preferences(run.user_id)
    try:
        notes = await team.notes.recall(run.user_id, run.request)
    except Exception as exc:  # any failure of the vector store
        # Old notes are nice to have. The run can do without them.
        logger.warning("notes not loaded: %s", exc)
        notes = []
    await run.record("memory", "decision", {"preferences": preferences, "notes": notes})
    return {"preferences": preferences, "notes": notes, "next": "supervisor"}


async def supervisor(state: State, runtime: Runtime[Context]) -> State:
    run, _ = _enter(state, runtime)
    turns = state.get("turns", 0) + 1
    if turns > run.limits.supervisor_turns:
        raise LimitReached(f"No answer after {run.limits.supervisor_turns} supervisor turns")
    step = await run_agent(
        run,
        "supervisor",
        prompts.SUPERVISOR,
        _situation(run, state),
        _choices(state),
        ends_with=frozenset(_NEXT),
    )
    # A model may also just answer, without calling finish.
    name, arguments = step.used[0][:2] if step.used else ("finish", {"answer": step.text})
    update: State = {"turns": turns, "next": _NEXT[name]}
    match name:
        case "finish":
            update["output"] = _output(run, state, arguments["answer"])
        case "ask_human":
            update["pending"] = {
                "action": "ask_human",
                "args": {"question": arguments["question"], "answer": ""},
                "reason": "The assistant needs your answer to go on",
            }
        case "research":
            update["instructions"] = "\n".join(f"- {q}" for q in arguments["questions"])
        case _:
            update["instructions"] = arguments["instructions"]
            if name == "write":
                update |= {"rejections": 0, "review": None}
    return update


async def researcher(state: State, runtime: Runtime[Context]) -> State:
    run, team = _enter(state, runtime)
    task = state["instructions"]
    outcome = await run_agent(run, "researcher", prompts.RESEARCHER, task, team.research)
    searches = [result for name, _, result in outcome.used if name == "rag_search"]
    finding = {
        "task": task,
        "found": outcome.text,
        "uncertain": any(result["confidence"] != "high" for result in searches),
    }
    findings = [*state.get("findings", []), finding]
    return {"findings": findings, "sources": run.sources, "next": "supervisor"}


async def writer(state: State, runtime: Runtime[Context]) -> State:
    run, _ = _enter(state, runtime)
    # This always has to happen, so code does it and saves a model call.
    style = await run.use("writer", STYLE_LOOKUP, "{}")
    parts = [
        f"Employee's request:\n{run.request}",
        f"Instructions:\n{state['instructions']}",
        f"Employee's preferences: {style['preferences'] or 'none known'}",
        f"Findings:\n{as_data('researcher', state.get('findings', []))}",
    ]
    review = state.get("review")
    if review and state.get("draft"):
        parts.append(f"Your last draft:\n{as_data('draft', state['draft'])}")
        parts.append(f"The reviewer rejected it:\n{as_data('reviewer', review['problems'])}")
    outcome = await run_agent(
        run,
        "writer",
        prompts.WRITER,
        "\n\n".join(parts),
        [DRAFT_EMAIL],
        ends_with=frozenset({"draft_email"}),
    )
    if not outcome.used:  # it wrote the email as its reply
        await run.use("writer", DRAFT_EMAIL, _as_draft(outcome.text))
    return {"draft": run.draft, "next": "reviewer"}


async def reviewer(state: State, runtime: Runtime[Context]) -> State:
    run, team = _enter(state, runtime)
    draft = state["draft"]
    assert draft is not None
    fixed_rules = await run.use(
        "reviewer", POLICY_CHECK, json.dumps({"text": f"{draft['subject']}\n{draft['body']}"})
    )
    review: dict[str, Any]
    if fixed_rules["passed"]:
        task = "\n\n".join(
            (
                f"Employee's request:\n{run.request}",
                f"Employee's preferences: {run.preferences or 'none known'}",
                f"Findings:\n{as_data('researcher', state.get('findings', []))}",
                f"Draft to check:\n{as_data('draft', draft)}",
            )
        )
        outcome = await run_agent(
            run,
            "reviewer",
            prompts.REVIEWER,
            task,
            [SUBMIT_REVIEW, *(t for t in team.research if t.name == "rag_search")],
            ends_with=frozenset({"submit_review"}),
        )
        verdicts = [args for name, args, _ in outcome.used if name == "submit_review"]
        # Without a verdict the draft isn't approved.
        review = verdicts[0] if verdicts else {"approved": False, "problems": [outcome.text]}
    else:
        review = {"approved": False, "problems": fixed_rules["problems"]}
    if review["approved"]:
        return {"review": review, "sources": run.sources, "next": "supervisor"}
    rejections = state.get("rejections", 0) + 1
    update: State = {"review": review, "sources": run.sources, "rejections": rejections}
    if rejections < MAX_REJECTIONS:
        return update | {"next": "writer"}
    problems = "; ".join(map(str, review["problems"]))
    pending = {
        "action": "use_draft",
        "args": draft,
        "reason": f"The reviewer rejected this draft {rejections} times: {problems}",
    }
    return update | {"pending": pending, "next": "approval"}


async def actor(state: State, runtime: Runtime[Context]) -> State:
    run, team = _enter(state, runtime)
    task = "\n\n".join(
        (
            f"Employee's request:\n{run.request}",
            f"Instructions:\n{state['instructions']}",
            f"Findings:\n{as_data('researcher', state.get('findings', []))}",
            f"Current draft:\n{as_data('draft', state.get('draft') or 'none')}",
        )
    )
    names = frozenset(tool.name for tool in team.actions)
    outcome = await run_agent(run, "actor", prompts.ACTOR, task, team.actions, ends_with=names)
    if not outcome.used:
        # It couldn't act. The supervisor has to know why.
        done = [*state.get("done", []), {"action": "none", "result": outcome.text}]
        return {"done": done, "next": "supervisor"}
    name, _, result = outcome.used[0]
    action = result["needs_approval"]
    pending = {"action": name, "args": action, "reason": _warnings(run, state, action)}
    return {"pending": pending, "next": "approval"}


async def approval(state: State, runtime: Runtime[Context]) -> State:
    """Stop here until a person decides. `interrupt` ends the run the first time, and
    returns the decision when the run is resumed. This node then starts again from its
    top, so nothing before `interrupt` may have an effect."""
    pending = state["pending"]
    assert pending is not None
    decision: dict[str, Any] = interrupt(pending)
    run, _ = _enter(state, runtime)
    await run.record("human", "approval", {"action": pending["action"], **decision})
    update: State = {"decision": decision, "pending": pending}
    if decision["status"] == "rejected":
        note = f" Reason: {decision['note']}" if decision["note"] else ""
        text = f"You rejected this step, so it was not done.{note}"
        output = _output(run, state, text) | {"rejected": pending["action"]}
        return update | {"output": output, "next": "remember"}
    match pending["action"]:
        case "ask_human":
            answer = decision["args"].get("answer") or decision["note"] or "Yes, go ahead."
            guidance = f"{pending['args']['question']} {answer}"
            return update | {
                "guidance": [*state.get("guidance", []), guidance],
                "next": "supervisor",
            }
        case "use_draft":
            draft: dict[str, str] = decision["args"]
            review = {"approved": True, "problems": []}
            return update | {"draft": draft, "review": review, "next": "supervisor"}
        case _:
            return update | {"next": "execute"}


async def execute(state: State, runtime: Runtime[Context]) -> State:
    run, team = _enter(state, runtime)
    pending, decision = state["pending"], state["decision"]
    assert pending is not None and decision is not None
    tool = next(tool for tool in team.actions if tool.name == pending["action"])
    if await run.claim(decision["approval_id"]):
        result = await run.perform(tool, decision["args"])
    else:
        # A worker stopped in the middle of this action. Sending an email twice is
        # worse than asking the employee to check.
        result = {"error": {"type": "unknown", "message": "It may already have been done"}}
    done = {"action": tool.name, "args": decision["args"], "result": result}
    return {"done": [*state.get("done", []), done], "pending": None, "next": "supervisor"}


async def remember(state: State, runtime: Runtime[Context]) -> State:
    """Save what is worth knowing next time. The answer is ready, so nothing that goes
    wrong here may lose it."""
    run, team = _enter(state, runtime)
    try:
        # Only the employee's own words are used. A document must not be able to plant
        # a "preference" that steers every later run.
        await run_agent(
            run,
            "memory",
            prompts.MEMORY,
            f"Known preferences: {run.preferences or 'none'}\n\nThe employee wrote:\n{run.request}",
            [save_preference(team.preferences)],
            ends_with=frozenset({"save_preference"}),
        )
        note = note_for(run.request, state["output"]["answer"])
        await team.notes.add(run.user_id, run.id, note)
    except (GatewayError, LimitReached) as exc:
        await run.record("memory", "error", {"message": str(exc)})
    except Exception as exc:  # any failure of the vector store
        logger.warning("note not saved: %s", exc)
    return {"next": END}


# --- helpers ---


def _choices(state: State) -> list[Tool[Any]]:
    used_up = set()
    if len(state.get("guidance", [])) >= MAX_QUESTIONS:
        used_up.add("ask_human")
    if len(state.get("findings", [])) >= MAX_RESEARCH:
        used_up.add("research")
    return [tool for tool in CHOICES if tool.name not in used_up]


def _situation(run: Run, state: State) -> str:
    """The request and all that has happened, as the supervisor sees it each turn. A new
    summary each time costs fewer tokens than one long conversation."""
    parts = [f"Employee's request:\n{run.request}"]
    if preferences := state.get("preferences"):
        parts.append(f"Employee's preferences: {preferences}")
    if notes := state.get("notes"):
        parts.append(f"Earlier requests:\n{as_data('memory', notes)}")
    if guidance := state.get("guidance"):
        parts.append("The employee also answered:\n" + "\n".join(guidance))
    if findings := state.get("findings"):
        shown = [{"task": f["task"], "found": f["found"]} for f in findings]
        parts.append(f"Findings:\n{as_data('researcher', shown)}")
    if draft := state.get("draft"):
        parts.append(f"Draft, approved by the reviewer but not sent:\n{as_data('writer', draft)}")
    if done := state.get("done"):
        shown = [{"action": d["action"], "result": d["result"]} for d in done]
        parts.append(f"Actions already taken:\n{as_data('actor', shown)}")
    if len(parts) == 1:
        parts.append("Nothing has been done yet.")
    return "\n\n".join(parts)


def _output(run: Run, state: State, answer: str) -> dict[str, Any]:
    cited = {int(n) for group in re.findall(r"\[([\d,\s]+)\]", answer) for n in group.split(",")}
    citations = [
        {"number": number} | source
        for number, source in enumerate(run.sources, start=1)
        if number in cited
    ]
    return {
        "answer": answer,
        "citations": citations,
        "draft": state.get("draft"),
        "actions": state.get("done", []),
    }


def _warnings(run: Run, state: State, action: dict[str, Any]) -> str:
    """What a person should know before they approve."""
    warnings = []
    if any(finding["uncertain"] for finding in state.get("findings", [])):
        warnings.append("Some of the facts behind this were not found or not certain.")
    if "to" in action and action["to"].lower() not in run.request.lower():
        warnings.append(f"You didn't mention the address {action['to']} yourself.")
    return " ".join(warnings)


def _as_draft(text: str) -> str:
    first, _, rest = text.partition("\n")
    match = re.match(r"\W*subject\W+(.+)", first, re.IGNORECASE)
    if match and rest.strip():
        return json.dumps({"subject": match[1].strip("* "), "body": rest.strip()})
    return json.dumps({"subject": "Your request", "body": text})


def _traced(
    node: Callable[[State, Runtime[Context]], Awaitable[State]],
) -> Any:
    name = node.__name__

    # LangGraph reads these annotations to know what to pass.
    async def run_node(state: State, runtime: Runtime[Context]) -> State:
        with tracing.tracer.start_as_current_span(name):
            return await node(state, runtime)

    return run_node


def build_graph(checkpointer: BaseCheckpointSaver[Any]) -> CompiledStateGraph[Any, Any, Any, Any]:
    graph = StateGraph(State, context_schema=Context)
    for node in (
        recall,
        supervisor,
        researcher,
        writer,
        reviewer,
        actor,
        execute,
        remember,
    ):
        graph.add_node(node.__name__, _traced(node))
    # It only waits, and `interrupt` would show up in the trace as an error.
    graph.add_node("approval", approval)
    graph.add_edge(START, "recall")
    graph.add_edge("recall", "supervisor")
    graph.add_edge("researcher", "supervisor")
    graph.add_edge("writer", "reviewer")
    graph.add_edge("execute", "supervisor")
    graph.add_edge("remember", END)
    # These nodes decide where to go, within what is listed here.
    choices = {
        "supervisor": list(_NEXT.values()),
        "reviewer": ["supervisor", "writer", "approval"],
        "actor": ["supervisor", "approval"],
        "approval": ["supervisor", "execute", "remember"],
    }
    for name, destinations in choices.items():
        graph.add_conditional_edges(name, lambda state: state["next"], destinations)
    return graph.compile(checkpointer=checkpointer)
