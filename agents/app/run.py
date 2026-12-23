"""One run: its sources and drafts, its limits, and the audit of all it does."""

import json
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from app import telemetry
from app.audit import Recorder, Step, StepType
from app.config import Limits
from app.gateway import ChatMessage, Model, Reply, ToolCall
from app.tools.base import Tool, ToolError, error_result


class LimitReached(Exception):
    pass


async def _always(_: str) -> bool:
    return True


@dataclass
class Run:
    """Every model and tool call goes through here, so none escapes the limits or
    the audit trail."""

    request: str
    model: Model
    recorder: Recorder
    limits: Limits = Limits()
    user_id: str = "demo"
    id: str = ""
    tokens: int = 0
    tool_calls: int = 0
    # Passages found so far. A citation [n] is the n-th of them.
    sources: list[dict[str, Any]] = field(default_factory=list)
    draft: dict[str, str] | None = None
    preferences: dict[str, str] = field(default_factory=dict)
    # Marks an approved action as started. False if it already was.
    claim: Callable[[str], Awaitable[bool]] = _always

    async def ask(
        self, agent: str, messages: Sequence[ChatMessage], tools: Sequence[Tool[Any]] = ()
    ) -> Reply:
        if self.tokens >= self.limits.tokens:
            raise LimitReached(f"The run used its {self.limits.tokens} tokens")
        with telemetry.step(agent, "model", "ask the model"):
            reply = await self.model.chat(messages, [tool.schema() for tool in tools])
        telemetry.model_replied(agent, reply)
        self.tokens += reply.tokens
        payload = {
            "messages": list(messages),
            "tools": [tool.name for tool in tools],
            "reply": reply.message,
            "model": reply.model,
        }
        await self.recorder.add(Step(agent, "model", payload, reply.tokens, reply.cost_usd))
        return reply

    async def use(self, agent: str, tool: Tool[Any], arguments: str) -> dict[str, Any]:
        """Call a tool. A failure is returned as data, so the agent can recover.

        A high-risk tool is never run here, whichever agent asks. What comes back is
        the action it would take, for a person to decide on.
        """
        if self.tool_calls >= self.limits.tool_calls:
            raise LimitReached(f"The run used its {self.limits.tool_calls} tool calls")
        self.tool_calls += 1
        known = len(self.sources)
        try:
            parsed = tool.parse(arguments)
            if tool.risk == "high":
                result = {"needs_approval": tool.propose(parsed, self)}
            else:
                with telemetry.step(agent, "tool", tool.name):
                    result = await tool.call(parsed, self)
        except ToolError as exc:
            result = error_result(exc)
        payload = {
            "tool": tool.name,
            "arguments": arguments,
            "result": result,
            "new_sources": self.sources[known:],
        }
        await self.recorder.add(Step(agent, "tool", payload))
        return result

    async def perform(self, tool: Tool[Any], action: dict[str, Any]) -> dict[str, Any]:
        """Run a high-risk action that a person has approved."""
        try:
            with telemetry.step("actor", "tool", tool.name):
                result = await tool.call(tool.validate_action(action), self)
        except ToolError as exc:
            result = error_result(exc)
        payload = {"tool": tool.name, "action": action, "result": result, "approved": True}
        await self.recorder.add(Step("actor", "tool", payload))
        return result

    async def record(self, agent: str, type_: StepType, payload: dict[str, Any]) -> None:
        await self.recorder.add(Step(agent, type_, payload))

    def cite(self, sources: Sequence[dict[str, Any]]) -> list[int]:
        """Number passages for the whole run, so two searches can't both have a [1]."""
        numbers = []
        for source in sources:
            known = [known["id"] for known in self.sources]
            if source["id"] not in known:
                self.sources.append(source)
                known.append(source["id"])
            numbers.append(known.index(source["id"]) + 1)
        return numbers


def as_data(name: str, content: Any) -> str:
    """Mark text that didn't come from the user as data. It can't close the tag early
    and pose as the prompt around it."""
    text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    text = re.sub(r"<(?=\s*/?\s*data)", "(", text, flags=re.IGNORECASE)
    return f'<data from="{name}">\n{text}\n</data>'


def tool_message(call: ToolCall, result: dict[str, Any]) -> ChatMessage:
    return {"role": "tool", "tool_call_id": call.id, "content": as_data(call.name, result)}
