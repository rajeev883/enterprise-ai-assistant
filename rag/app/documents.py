"""The shapes that pass between loading, chunking and indexing."""

import hashlib
from dataclasses import dataclass, field


@dataclass(frozen=True)
class RawDocument:
    """A file as it arrived, before parsing."""

    source: str  # a stable name, such as "people-group/expenses.md"
    content: bytes
    url: str | None = None
    last_updated: str | None = None  # ISO date

    @property
    def content_hash(self) -> str:
        # The metadata is stored with each chunk, so a change to it counts too.
        digest = hashlib.sha256(self.content)
        digest.update(f"\0{self.url}\0{self.last_updated}".encode())
        return digest.hexdigest()


@dataclass(frozen=True)
class Block:
    """A paragraph, list, table or code block, and where it was found."""

    text: str
    section: tuple[str, ...] = ()
    page: int | None = None
    table_header: str | None = None  # repeated when a long table is split


@dataclass(frozen=True)
class Document:
    source: str
    title: str
    blocks: list[Block]
    url: str | None = None
    last_updated: str | None = None


@dataclass(frozen=True)
class Chunk:
    source: str
    title: str
    text: str
    index: int
    section: tuple[str, ...] = field(default=())
    page: int | None = None
    url: str | None = None
    last_updated: str | None = None

    @property
    def id(self) -> str:
        # Includes the text, so a citation never points at a passage that has
        # since changed. The old id returns 404 instead.
        key = f"{self.source}\0{self.index}\0{self.text}"
        return hashlib.sha256(key.encode()).hexdigest()[:16]

    @property
    def section_path(self) -> str:
        return " > ".join(self.section)

    @property
    def search_text(self) -> str:
        """What is embedded and indexed: the passage with its headings."""
        return f"{heading_line(self.title, self.section)}\n\n{self.text}"


def heading_line(title: str, section: tuple[str, ...]) -> str:
    return " > ".join((title, *section))
