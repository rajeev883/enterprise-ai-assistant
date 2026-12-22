from pathlib import Path

import chromadb
import pytest

from app.documents import Chunk
from app.retrieval import Mode, Retriever, reciprocal_rank_fusion
from app.store import KeywordIndex, VectorStore, tokenize
from tests.conftest import FakeEmbedder, FakeReranker


def test_fusion_prefers_what_both_lists_found() -> None:
    assert reciprocal_rank_fusion([["a", "b", "c"], ["d", "b", "e"]])[0] == "b"


def test_fusion_scores_follow_the_formula() -> None:
    # a: 1/61 = 0.01639, c: 1/62 + 1/63 = 0.03200, b: 1/62 = 0.01613
    assert reciprocal_rank_fusion([["a", "c"], ["x", "b", "c"]]) == ["c", "a", "x", "b"]


def test_fusion_of_nothing_is_empty() -> None:
    assert reciprocal_rank_fusion([[], []]) == []


def test_tokenize_joins_plurals_and_keeps_codes() -> None:
    assert tokenize("The policies' Expenses") == ["policy", "expense"]
    assert tokenize("SOC-2 access") == ["soc-2", "soc", "2", "access"]
    assert tokenize("What is the status of this?") == ["status"]


def chunk(text: str, source: str = "a.md", index: int = 0) -> Chunk:
    return Chunk(source, "Guide", text, index, ("Part", "Rules"), 3, None, "2026-01-02")


TEXTS = [
    "Hotels cost at most 200 dollars a night.",
    "Laptops are replaced every three years.",
    "Error code XK-4471 means the badge has expired.",
]


@pytest.fixture
def store(request: pytest.FixtureRequest) -> VectorStore:
    store = VectorStore(chromadb.EphemeralClient(), f"test-{abs(hash(request.node.name))}")
    chunks = [chunk(text, index=n) for n, text in enumerate(TEXTS)]
    store.replace("a.md", chunks, FakeEmbedder().embed_passages([c.search_text for c in chunks]))
    return store


@pytest.mark.parametrize("mode", ["dense", "bm25", "hybrid", "hybrid_rerank"])
def test_every_mode_finds_the_passage(store: VectorStore, mode: Mode) -> None:
    keywords = KeywordIndex.build(store.all())
    retriever = Retriever(store, keywords, FakeEmbedder(), FakeReranker())
    found = retriever.retrieve("What does code XK-4471 mean?", 2, mode)
    assert found[0].chunk.text == TEXTS[2]
    assert len(found) <= 2


def test_store_returns_chunks_as_they_were_saved(store: VectorStore) -> None:
    original = chunk(TEXTS[1], index=1)
    assert store.get([original.id, "missing"]) == {original.id: original}


def test_replacing_a_document_drops_its_old_chunks(store: VectorStore) -> None:
    other, new = chunk("Kept.", source="b.md"), chunk("Hotels cost at most 300 dollars.")
    store.replace("b.md", [other], [FakeEmbedder().embed_query("Kept.")])
    store.replace("a.md", [new], [FakeEmbedder().embed_query(new.text)])
    assert set(store.all()) == {other.id, new.id}


def test_keyword_index_survives_a_restart(tmp_path: Path) -> None:
    chunks = {text: chunk(text) for text in TEXTS}
    KeywordIndex.build(chunks).save(tmp_path / "bm25.json")
    loaded = KeywordIndex.load(tmp_path / "bm25.json")
    assert loaded is not None
    assert loaded.search("laptops", 5) == [TEXTS[1]]
    assert loaded.search("unicorns", 5) == []
    assert loaded.search("what is the", 5) == []
    assert KeywordIndex.build({}).search("laptops", 5) == []
