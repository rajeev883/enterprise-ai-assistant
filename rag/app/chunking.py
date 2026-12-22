"""Split documents into passages small enough to embed and to cite."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from itertools import groupby
from typing import Literal

from app.documents import Block, Chunk, Document, heading_line

Strategy = Literal["structure", "fixed"]
TokenCounter = Callable[[str], int]

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[*])")


@dataclass(frozen=True)
class ChunkSettings:
    strategy: Strategy = "structure"
    max_tokens: int = 400  # headings included; the embedding model reads 512
    overlap_tokens: int = 50
    min_tokens: int = 60  # a shorter section is joined to the one after it


@dataclass(frozen=True)
class _Unit:
    """The smallest piece that is never split."""

    text: str
    tokens: int
    block: Block
    joiner: str  # what separates it from the unit before


def chunk_document(document: Document, settings: ChunkSettings, count: TokenCounter) -> list[Chunk]:
    groups: list[tuple[tuple[str, ...] | None, list[Block]]]
    if settings.strategy == "structure":
        groups = [*_sections(document.blocks, settings.min_tokens, count)]
    else:
        # The baseline: ignore headings and cut the whole text by size.
        groups = [(None, document.blocks)]

    chunks: list[Chunk] = []
    for section, blocks in groups:
        heading = heading_line(document.title, section or blocks[0].section)
        budget = max(50, settings.max_tokens - count(heading))
        for text, first in _pack(blocks, budget, settings.overlap_tokens, count):
            chunks.append(
                Chunk(
                    source=document.source,
                    title=document.title,
                    text=text,
                    index=len(chunks),
                    section=first.section if section is None else section,
                    page=first.page,
                    url=document.url,
                    last_updated=document.last_updated,
                )
            )
    return chunks


def _sections(
    blocks: list[Block], min_tokens: int, count: TokenCounter
) -> list[tuple[tuple[str, ...], list[Block]]]:
    """Group blocks by heading, joining a very short section to the next one."""
    sections = [(path, list(group)) for path, group in groupby(blocks, key=lambda b: b.section)]
    merged: list[tuple[tuple[str, ...], list[Block]]] = []
    for path, group in sections:
        if merged:
            previous_path, previous = merged[-1]
            shared = _common_prefix(previous_path, path)
            related = (
                shared == previous_path or len(shared) == len(path) - 1 == len(previous_path) - 1
            )
            if related and sum(count(b.text) for b in previous) < min_tokens:
                # The heading would vanish from the path, so keep it in the text.
                label = " > ".join(path[len(shared) :])
                head = [Block(label, path, group[0].page)] if label else []
                own = " > ".join(previous_path[len(shared) :])
                lead = [Block(own, previous_path, previous[0].page)] if own else []
                merged[-1] = (shared, [*lead, *previous, *head, *group])
                continue
        merged.append((path, group))
    return merged


def _common_prefix(a: tuple[str, ...], b: tuple[str, ...]) -> tuple[str, ...]:
    length = 0
    while length < min(len(a), len(b)) and a[length] == b[length]:
        length += 1
    return a[:length]


def _pack(
    blocks: list[Block], budget: int, overlap: int, count: TokenCounter
) -> list[tuple[str, Block]]:
    """Fill each chunk up to the budget, then start the next with some overlap."""
    # A unit leaves room for the overlap in front of it.
    units = [unit for block in blocks for unit in _split_block(block, budget - overlap, count)]
    packed: list[tuple[str, Block]] = []
    current: list[_Unit] = []
    size = 0
    for unit in units:
        if current and size + unit.tokens > budget:
            text = _join(current)
            packed.append((text, current[0].block))
            current, size = [], 0
            header = unit.block.table_header
            if header and unit.joiner == "\n":  # in the middle of a table
                current = [_Unit(header, count(header), unit.block, "\n\n")]
            elif tail := _tail(text, overlap, count):
                current = [_Unit(tail, count(tail), unit.block, "\n\n")]
            size = sum(u.tokens for u in current)
            if size + unit.tokens > budget:
                current, size = [], 0
        current.append(unit)
        size += unit.tokens
    if current:
        packed.append((_join(current), current[0].block))
    return packed


def _join(units: list[_Unit]) -> str:
    return "".join(
        unit.text if position == 0 else unit.joiner + unit.text
        for position, unit in enumerate(units)
    ).strip()


def _tail(text: str, limit: int, count: TokenCounter) -> str:
    """The last whole sentences or lines of a chunk that fit in the limit."""
    start = len(text)
    ends = [m.end() for m in re.finditer(r"\n+|(?<=[.!?])\s+", text)]
    for position in reversed(ends):
        if count(text[position:]) > limit:
            break
        start = position
    return text[start:].strip()


def _split_block(block: Block, limit: int, count: TokenCounter) -> list[_Unit]:
    """Keep a block whole if it fits. Otherwise cut at lines, sentences, then words."""
    tokens = count(block.text)
    if tokens <= limit:
        return [_Unit(block.text, tokens, block, "\n\n")]
    units: list[_Unit] = []
    for line in block.text.split("\n"):
        pieces = [line] if count(line) <= limit else _SENTENCE_END.split(line)
        for number, piece in enumerate(pieces):
            for part in _split_words(piece, limit, count):
                joiner = "\n\n" if not units else "\n" if number == 0 else " "
                units.append(_Unit(part, count(part), block, joiner))
    return units


def _split_words(text: str, limit: int, count: TokenCounter) -> list[str]:
    if count(text) <= limit:
        return [text] if text.strip() else []
    words = text.split()
    if len(words) < 2:
        # One enormous "word", such as encoded data. Halve it by characters.
        middle = len(text) // 2
        return [
            *_split_words(text[:middle], limit, count),
            *_split_words(text[middle:], limit, count),
        ]
    middle = len(words) // 2
    return [
        *_split_words(" ".join(words[:middle]), limit, count),
        *_split_words(" ".join(words[middle:]), limit, count),
    ]
