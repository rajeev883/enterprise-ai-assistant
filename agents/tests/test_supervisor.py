import pytest
from conftest import ScriptedModel, calls, make_run, says

from app.run import LimitReached
from app.supervisor import supervise
from app.tools.rag_search import rag_search


async def test_research_then_answer_with_run_wide_citations(search):
    model = ScriptedModel(
        calls(("research", {"questions": ["What is the hotel limit?"]})),
        calls(("rag_search", {"question": "What is the hotel limit?"})),
        says("$300 a night [1]."),
        calls(("research", {"questions": ["How early to book a flight?"]})),
        calls(("rag_search", {"question": "How early to book a flight?"})),
        says("21 days [2][1]."),
        calls(("finish", {"answer": "$300 [1], 21 days [2]."})),
    )
    run = make_run(model)
    async with search.client() as client:
        answer = await supervise(run, [rag_search(client, "http://rag", 0)])
    assert answer == "$300 [1], 21 days [2]."
    # The second search called its passages 1 and 2. The hotel passage was already 1.
    assert [source["id"] for source in run.sources] == ["hotel", "flight"]
    assert "Book 21 days ahead [2][1]." in model.asked[5][-1]["content"]


async def test_the_supervisor_cannot_go_on_forever(search):
    ask = calls(("research", {"questions": ["hotel?"]}))
    model = ScriptedModel(ask, says("$300"), ask, says("$300"))
    with pytest.raises(LimitReached, match="2 supervisor turns"):
        await supervise(make_run(model, supervisor_turns=2), [])
