import httpx
import pytest

from app.documents import Block, Chunk, Document
from app.gateway import Gateway
from eval.fetch_corpus import _page_url
from eval.run import read_judgement, summarize_answers
from eval.scoring import (
    Question,
    first_relevant_rank,
    load_questions,
    mean_reciprocal_rank,
    missing_evidence,
    recall_at,
)

QUESTION = Question("q", "Limit?", "$200", "a.md", ("limit is $200 a night",))


def chunk(text: str) -> Chunk:
    return Chunk("a.md", "Guide", text, 0)


def test_relevance_ignores_formatting_but_not_numbers() -> None:
    chunks = [chunk("The limit is $2000 a night."), chunk("The **limit** is\n$200 a night!")]
    assert first_relevant_rank(chunks, QUESTION) == 2
    assert first_relevant_rank(chunks[:1], QUESTION) is None


def test_metrics() -> None:
    ranks = [1, 4, 6, None]
    assert recall_at(ranks, 5) == 0.5
    assert mean_reciprocal_rank(ranks) == pytest.approx((1 + 1 / 4 + 1 / 6) / 4)


def test_changed_documents_are_noticed() -> None:
    def document(text: str) -> Document:
        return Document("a.md", "Guide", [Block(text)])

    assert missing_evidence([QUESTION], [document("The limit is $200 a night.")]) == []
    assert missing_evidence([QUESTION], [document("The limit is $300 a night.")]) == ["q"]
    assert missing_evidence([QUESTION], []) == ["q"]


def test_question_set_is_complete() -> None:
    questions = load_questions()
    assert len({question.id for question in questions}) == len(questions)
    assert 30 <= len(questions) <= 50
    assert sum(not question.answerable for question in questions) >= 5
    assert all(bool(q.evidence) == bool(q.source) == q.answerable for q in questions)


def test_judgement_is_read_and_never_guessed() -> None:
    good = read_judgement("ANSWER: CORRECT\n1: SUPPORTED\n2: UNSUPPORTED\n9: SUPPORTED", 2)
    assert good == {"verdict": "CORRECT", "claims": 2, "claims_supported": 1}
    assert read_judgement("Looks good to me", 1)["verdict"] == "UNREADABLE"
    assert read_judgement("ANSWER: INCORRECT", 0)["verdict"] == "UNREADABLE"


def test_summary_counts_each_kind_of_question_once() -> None:
    row = {"claims": 2, "claims_supported": 1, "removed": []}
    metrics = summarize_answers(
        [
            {**row, "id": "hotel-limit", "verdict": "CORRECT"},
            {**row, "id": "sick-days", "verdict": "REFUSED", "claims": 0, "claims_supported": 0},
            {**row, "id": "no-capital", "verdict": "REFUSED"},
            {**row, "id": "no-jira", "verdict": "ANSWERED"},
        ]
    )
    assert metrics["correct"] == "1/2 (50%)"
    assert metrics["wrongly_refused"] == "1/2 (50%)"
    assert metrics["citation_precision"] == "1/2 (50%)"
    assert metrics["refusal_accuracy"] == "1/2 (50%)"


@pytest.mark.parametrize(
    ("path", "page"),
    [("a/_index.md", "a"), ("a/b.md", "a/b"), ("a/c/index.md", "a/c")],
)
def test_page_urls(path: str, page: str) -> None:
    assert _page_url(path) == f"https://handbook.gitlab.com/handbook/{page}/"


@pytest.mark.parametrize(("use_cache", "header"), [(True, None), (False, "no-store")])
async def test_the_eval_can_turn_off_saved_answers(use_cache: bool, header: str | None) -> None:
    sent = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request.headers.get("cache-control"))
        choice = {"message": {"content": "Hi"}, "finish_reason": "stop"}
        return httpx.Response(200, json={"choices": [choice]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        gateway = Gateway(client, "http://gateway", "key", use_cache)
        assert await gateway.complete("smart", "system", "user", 9) == "Hi"
    assert sent == [header]
