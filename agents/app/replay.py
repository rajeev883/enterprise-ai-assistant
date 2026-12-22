"""Run a finished run again from its audit trail, without a model, a tool or a person.

python -m app.replay <run id>

The recorded replies and results take the place of the real ones, while the graph
runs as usual. The same output shows that the trail is complete, and that nothing
which isn't in it had a part in the result.
"""

import asyncio
import os
import sys
from collections.abc import Iterator, Sequence
from typing import Any
from uuid import UUID

import httpx
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.audit import MemoryRecorder
from app.config import Limits, Settings
from app.gateway import ChatMessage, Reply, ToolCall
from app.graph import Context, Team, build_graph
from app.memory import MemoryPreferences
from app.office import MemoryOffice
from app.run import Run
from app.services import NoNotes, actions, open_store
from app.store import Row
from app.tools.base import Tool, ToolError
from app.tools.office import ticket_lookup
from app.tools.rag_search import rag_search


class Mismatch(Exception):
    """The run took another path than the one recorded."""


class RecordedModel:
    def __init__(self, steps: Iterator[Row]) -> None:
        self._steps = steps

    async def chat(self, messages: Sequence[ChatMessage], tools: Sequence[dict[str, Any]]) -> Reply:
        step = next(self._steps, None)
        if step is None:
            raise Mismatch("The run asked the model more often than recorded")
        payload = step["payload_json"]
        if payload["messages"] != list(messages):
            raise Mismatch(f"The {step['agent']} was asked something else, at step {step['id']}")
        message = payload["reply"]
        calls = tuple(
            ToolCall(c["id"], c["function"]["name"], c["function"]["arguments"])
            for c in message.get("tool_calls") or []
        )
        return Reply(message["content"] or "", calls, message, payload["model"], step["tokens"])


class RecordedRun(Run):
    """Looks up what each tool returned instead of calling it."""

    recorded: Iterator[Row]

    async def use(self, agent: str, tool: Tool[Any], arguments: str) -> dict[str, Any]:
        payload = self._next(tool.name)
        if payload["arguments"] != arguments:
            raise Mismatch(f"{tool.name} was called with other arguments")
        self.sources.extend(payload["new_sources"])
        result: dict[str, Any] = payload["result"]
        if tool.name == "draft_email" and "error" not in result:
            await tool.call(tool.parse(arguments), self)  # only changes the run itself
        return result

    async def perform(self, tool: Tool[Any], action: dict[str, Any]) -> dict[str, Any]:
        payload = self._next(tool.name)
        if payload["action"] != action:
            raise Mismatch(f"{tool.name} was approved with other arguments")
        result: dict[str, Any] = payload["result"]
        return result

    def _next(self, name: str) -> Row:
        step = next(self.recorded, None)
        if step is None or step["payload_json"]["tool"] != name:
            raise Mismatch(f"{name} was not the next tool")
        payload: Row = step["payload_json"]
        return payload


def without_first_tries(steps: Sequence[Row]) -> list[Row]:
    """Leave out what a node did before it was cut off and started again."""
    agents = {"recall": "memory", "remember": "memory", "execute": "actor", "approval": "human"}
    kept: list[Row] = []
    for step in steps:
        if step["agent"] != "system":
            kept.append(step)
        elif node := step["payload_json"].get("restarted"):
            # A node never follows one of the same agent, so its steps are the last ones.
            while kept and kept[-1]["agent"] == agents.get(node, node):
                kept.pop()
    return kept


async def replay(run: Row, steps: Sequence[Row], settings: Settings) -> dict[str, Any]:
    """The output of the replayed run, to compare with the recorded one."""
    steps = without_first_tries(steps)

    def of(type_: str) -> Iterator[Row]:
        return iter([step for step in steps if step["step_type"] == type_])

    [recalled] = [s for s in steps if s["agent"] == "memory" and s["step_type"] == "decision"]
    office = MemoryOffice()
    async with httpx.AsyncClient() as never_used:
        team = Team(
            research=[rag_search(never_used, "", 0), ticket_lookup(office)],
            actions=actions(office, settings),
            preferences=MemoryPreferences(
                {run["user_id"]: recalled["payload_json"]["preferences"]}
            ),
            notes=_RecalledNotes(recalled["payload_json"]["notes"]),
        )
        again = RecordedRun(
            run["input"],
            RecordedModel(of("model")),
            MemoryRecorder(),
            Limits(supervisor_turns=10**6, tool_calls=10**6, tokens=10**9),
            user_id=run["user_id"],
            id=str(run["id"]),
        )
        again.recorded = of("tool")
        graph = build_graph(InMemorySaver())
        config: Any = {"configurable": {"thread_id": "replay"}, "recursion_limit": 100}
        context = Context(again, team)
        state = await graph.ainvoke({"turns": 0}, config, context=context)
        for approval in of("approval"):
            decision = {k: v for k, v in approval["payload_json"].items() if k != "action"}
            state = await graph.ainvoke(Command(resume=decision), config, context=context)
    output: dict[str, Any] = state["output"]
    return output


class _RecalledNotes(NoNotes):
    def __init__(self, notes: list[str]) -> None:
        self._notes = notes

    async def recall(self, user_id: str, text: str) -> list[str]:
        return self._notes


async def main(run_id: UUID) -> int:
    settings = Settings.from_env(os.environ)
    async with open_store(settings) as (_, store):
        run = await store.run(run_id)
        if run is None:
            print("No such run")
            return 1
        if run["output"] is None:
            print(f"The run has no output to compare with. Its status is {run['status']}.")
            return 1
        steps = await store.steps(run_id)
    for step in steps:
        payload = step["payload_json"]
        detail = payload.get("tool") or payload.get("model") or payload.get("status") or ""
        print(f"{step['created_at']:%H:%M:%S}  {step['agent']:<11} {step['step_type']:<9} {detail}")
    try:
        output = await replay(run, steps, settings)
    except (Mismatch, ToolError) as exc:
        print(f"\nThe replay took another path: {exc}")
        return 1
    same = output == run["output"]
    print(
        f"\n{output['answer']}\n\n{'Same output as recorded.' if same else 'The output differs!'}"
    )
    return 0 if same else 1


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    sys.exit(asyncio.run(main(UUID(sys.argv[1]))))
