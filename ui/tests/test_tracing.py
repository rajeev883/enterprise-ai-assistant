"""Which calls start a trace."""

import httpx
import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app import services

ANSWER = '{"draft": "At"}\n{"answer": {"answer": "At most $300."}}\n'


@pytest.fixture
def sent(monkeypatch):
    """The traceparent of each call: (path, trace id, whether it is recorded)."""
    if not isinstance(trace.get_tracer_provider(), TracerProvider):
        trace.set_tracer_provider(TracerProvider())
    calls = []

    def handle(request):
        _, trace_id, _, flags = request.headers["traceparent"].split("-")
        calls.append((request.url.path, trace_id, int(flags, 16) & 1 == 1))
        if request.url.path == "/ask/stream":
            return httpx.Response(200, text=ANSWER)
        return httpx.Response(200, json={"id": "r1"})

    client = httpx.Client(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(services, "client", client)
    return calls


def test_what_a_person_does_is_traced_and_polling_is_not(sent):
    list(services.ask("What do hotels cost?"))
    services.start_run("Email Dana")
    services.run("r1")
    services.decide("a1", "approve")
    assert [(path, traced) for path, _, traced in sent] == [
        ("/ask/stream", True),
        ("/runs", True),
        ("/runs/r1", False),
        ("/approvals/a1", True),
    ]
    assert len({trace_id for _, trace_id, _ in sent}) == 4


def test_a_question_that_fails_is_marked_in_its_trace(monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr("app.tracing.tracer", provider.get_tracer("test"))
    refuse = httpx.MockTransport(lambda _: httpx.Response(429, json={"detail": "Slow down"}))
    monkeypatch.setattr(services, "client", httpx.Client(transport=refuse))
    with pytest.raises(services.Problem):
        list(services.ask("What do hotels cost?"))
    [span] = exporter.get_finished_spans()
    assert (span.name, span.status.status_code) == ("question", trace.StatusCode.ERROR)
