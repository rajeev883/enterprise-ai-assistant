"""The eval's arithmetic, kept apart from the models so it can be tested."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from app.documents import Chunk, Document

QUESTIONS_FILE = Path(__file__).with_name("questions.yaml")


@dataclass(frozen=True)
class Question:
    id: str
    question: str
    answer: str | None = None  # None: the documents don't answer it
    source: str | None = None
    evidence: tuple[str, ...] = ()

    @property
    def answerable(self) -> bool:
        return self.answer is not None


def load_questions(path: Path = QUESTIONS_FILE) -> list[Question]:
    rows: list[dict[str, Any]] = yaml.safe_load(path.read_text("utf-8"))
    return [Question(**{**row, "evidence": tuple(row.get("evidence", ()))}) for row in rows]


def normalize(text: str) -> str:
    """Letters, digits and currency only, so formatting can't hide a match."""
    return " ".join(re.findall(r"[^\W_]+|[$£€%]", text.lower()))


def is_relevant(chunk: Chunk, question: Question) -> bool:
    text = f" {normalize(chunk.text)} "
    return any(f" {normalize(phrase)} " in text for phrase in question.evidence)


def missing_evidence(questions: Sequence[Question], documents: Sequence[Document]) -> list[str]:
    """Questions whose source no longer contains the evidence, so can't be scored."""
    texts = {
        document.source: f" {normalize(' '.join(block.text for block in document.blocks))} "
        for document in documents
    }
    missing = []
    for question in questions:
        text = texts.get(question.source or "", "")
        found = any(f" {normalize(phrase)} " in text for phrase in question.evidence)
        if question.answerable and not found:
            missing.append(question.id)
    return missing


def first_relevant_rank(chunks: Sequence[Chunk], question: Question) -> int | None:
    for rank, chunk in enumerate(chunks, start=1):
        if is_relevant(chunk, question):
            return rank
    return None


def recall_at(ranks: Sequence[int | None], k: int) -> float:
    return sum(rank is not None and rank <= k for rank in ranks) / len(ranks)


def mean_reciprocal_rank(ranks: Sequence[int | None]) -> float:
    return sum(1 / rank for rank in ranks if rank) / len(ranks)
