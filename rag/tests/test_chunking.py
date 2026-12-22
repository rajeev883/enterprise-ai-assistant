from app.chunking import ChunkSettings, chunk_document
from app.documents import Block, Chunk, Document

LONG = " ".join(f"Sentence number {n} has some words in it." for n in range(40))


def words(text: str) -> int:
    return len(text.split())


def chunks_of(blocks: list[Block], **settings: object) -> list[Chunk]:
    options = {"max_tokens": 100, "overlap_tokens": 20, "min_tokens": 10} | settings
    return chunk_document(Document("a.md", "Guide", blocks), ChunkSettings(**options), words)  # type: ignore[arg-type]


def test_sections_are_not_mixed() -> None:
    first, second = "One " * 20, "Two " * 20
    chunks = chunks_of([Block(first.strip(), ("A",)), Block(second.strip(), ("B",))])
    assert [(c.section, c.text) for c in chunks] == [
        (("A",), first.strip()),
        (("B",), second.strip()),
    ]
    assert chunks[0].search_text.startswith("Guide > A\n\n")


def test_long_text_is_cut_at_sentences_with_overlap() -> None:
    chunks = chunks_of([Block(LONG, ("A",))])
    assert len(chunks) > 3
    assert all(words(chunk.search_text) <= 100 for chunk in chunks)
    assert all(chunk.text.endswith(".") for chunk in chunks)
    for before, after in zip(chunks, chunks[1:], strict=False):
        assert after.text.startswith("Sentence number")
        shared = [n for n in range(40) if all(f"number {n} has" in c.text for c in (before, after))]
        assert len(shared) == 2  # two 8-word sentences fit in 20 words
        assert before.text.endswith(f"number {shared[-1]} has some words in it.")
    for number in range(40):  # nothing is lost
        assert any(f"number {number} has" in chunk.text for chunk in chunks)


def test_split_table_repeats_its_header() -> None:
    header = "| Country | Days |\n|---|---|"
    rows = "\n".join(f"| Country{n} | {n} |" for n in range(40))
    chunks = chunks_of([Block(f"{header}\n{rows}", ("Leave",), table_header=header)])
    assert len(chunks) > 1
    assert all(chunk.text.startswith(header) for chunk in chunks)
    assert all(chunk.text.count("| Days |") == 1 for chunk in chunks)


def test_short_section_joins_the_next_and_keeps_its_heading() -> None:
    chunks = chunks_of([Block("See below.", ("A", "Intro")), Block("Word " * 30, ("A", "Rules"))])
    assert len(chunks) == 1
    assert chunks[0].section == ("A",)
    assert chunks[0].text.startswith("Intro\n\nSee below.\n\nRules\n\nWord")


def test_fixed_strategy_ignores_headings() -> None:
    blocks = [Block("One " * 20, ("A",)), Block("Two " * 20, ("B",))]
    [chunk] = chunks_of(blocks, strategy="fixed")
    assert "One" in chunk.text and "Two" in chunk.text
    assert chunk.section == ("A",)


def test_page_is_where_the_chunk_starts() -> None:
    blocks = [Block("One " * 60, page=1), Block("Two " * 60, page=2)]
    assert [chunk.page for chunk in chunks_of(blocks)] == [1, 2]


def test_one_enormous_word_is_split() -> None:
    chunks = chunk_document(
        Document("a.md", "Guide", [Block("x" * 5000)]), ChunkSettings(), lambda text: len(text) // 2
    )
    assert "".join(chunk.text for chunk in chunks).count("x") >= 5000
    assert all(len(chunk.text) <= 900 for chunk in chunks)


def test_id_changes_with_the_text() -> None:
    [old] = chunks_of([Block("The limit is $100.")])
    [new] = chunks_of([Block("The limit is $200.")])
    assert old.id != new.id
