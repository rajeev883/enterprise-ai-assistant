"""What a trace and the metrics show about a question."""

import httpx
import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from prometheus_client import REGISTRY

from app import telemetry
from tests.conftest import FakeGateway
from tests.test_api import EXPENSES, add, cite_everything

QUESTION = {"question": "What do hotels cost?"}

EXPORTER = InMemorySpanExporter()
TRACE_ID = "0af7651916cd43dd8448eb211c80319c"
CALLER = {"traceparent": f"00-{TRACE_ID}-b7ad6b7169203331-01"}
UNTRACED = {"traceparent": f"00-{TRACE_ID}-b7ad6b7169203331-00"}


@pytest.fixture
def spans():
    """The spans that ended since the test began."""
    if not isinstance(trace.get_tracer_provider(), TracerProvider):
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(EXPORTER))
        trace.set_tracer_provider(provider)
    EXPORTER.clear()
    return EXPORTER.get_finished_spans


def metric(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0


@pytest.mark.parametrize("path", ["/ask", "/ask/stream"])
async def test_every_stage_is_in_the_callers_trace(
    client: httpx.AsyncClient, gateway: FakeGateway, spans, path: str
) -> None:
    await add(client, ("a.md", EXPENSES))
    gateway.reply = cite_everything
    answered = metric("rag_answer_seconds_count")
    EXPORTER.clear()
    await client.post(path, json=QUESTION, headers=CALLER)

    found = {span.name: span for span in spans()}
    assert set(found) == {f"POST {path}", *telemetry.STAGES}
    assert {format(span.context.trace_id, "032x") for span in found.values()} == {TRACE_ID}
    request, retrieve = found[f"POST {path}"], found["retrieve"]
    assert found["generate"].parent.span_id == request.context.span_id
    assert found["rerank"].parent.span_id == retrieve.context.span_id
    assert request.attributes["rag.confidence"] == "high"
    # The gateway's part hangs below the stage that called it.
    asked, checked = (sent.split("-") for sent in gateway.traces[-2:])
    assert (asked[1], int(asked[2], 16)) == (TRACE_ID, found["generate"].context.span_id)
    assert (checked[1], int(checked[2], 16)) == (TRACE_ID, found["verify"].context.span_id)
    assert metric("rag_answer_seconds_count") == answered + 1


@pytest.mark.parametrize("path", ["/ask", "/ask/stream"])
async def test_errors_are_counted_by_cause(
    client: httpx.AsyncClient, gateway: FakeGateway, path: str
) -> None:
    await add(client, ("a.md", EXPENSES))
    answered = metric("rag_answer_seconds_count")
    for status, cause in ((429, "limit"), (500, "gateway")):
        before = metric("rag_failures_total", cause=cause)
        gateway.reply = lambda body, status=status: httpx.Response(status, json={})
        await client.post(path, json=QUESTION)
        assert metric("rag_failures_total", cause=cause) == before + 1
    assert metric("rag_answer_seconds_count") == answered


async def test_metrics_show_the_size_of_the_index(client: httpx.AsyncClient) -> None:
    await add(client, ("a.md", EXPENSES))
    assert "rag_passages 1.0" in (await client.get("/metrics")).text
