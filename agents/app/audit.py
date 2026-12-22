"""The audit trail: what every agent, tool and person did in a run."""

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal, Protocol

StepType = Literal["model", "tool", "decision", "approval", "error"]


@dataclass(frozen=True)
class Step:
    agent: str
    type: StepType
    payload: dict[str, Any]
    tokens: int = 0
    cost_usd: Decimal = Decimal(0)


class Recorder(Protocol):
    async def add(self, step: Step) -> None: ...


@dataclass
class MemoryRecorder:
    """Keeps the steps in a list, for tests, the command line and evals."""

    steps: list[Step] = field(default_factory=list)

    async def add(self, step: Step) -> None:
        self.steps.append(step)
