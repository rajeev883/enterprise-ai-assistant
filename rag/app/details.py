"""Records how one answer was made: what the search found, and which models were asked.

The record travels in a context variable, because the model calls happen deep inside the
answerer, which the eval also uses and which needs none of this.
"""

import time
from collections.abc import Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from app.retrieval import Passage


@dataclass(frozen=True)
class ModelCall:
    provider: str
    model: str
    seconds: float
    cost_usd: Decimal
    from_backup: bool


@dataclass
class Record:
    started: float = field(default_factory=time.perf_counter)
    search_seconds: float = 0
    passages: Sequence[Passage] = ()
    calls: list[ModelCall] = field(default_factory=list)  # the draft, then the check

    def searched(self, passages: Sequence[Passage]) -> None:
        self.search_seconds = time.perf_counter() - self.started
        self.passages = passages

    @property
    def seconds(self) -> float:
        return time.perf_counter() - self.started


_current: ContextVar[Record | None] = ContextVar("answer_record", default=None)


def start() -> Record:
    """Model calls made from now on, for this request, go into the record."""
    record = Record()
    _current.set(record)
    return record


def add_call(provider: str, model: str, started: float, cost: str, from_backup: bool) -> None:
    if record := _current.get():
        seconds = time.perf_counter() - started
        record.calls.append(ModelCall(provider, model, seconds, _dollars(cost), from_backup))


def _dollars(text: str) -> Decimal:
    try:
        return Decimal(text)
    except InvalidOperation:
        return Decimal(0)
