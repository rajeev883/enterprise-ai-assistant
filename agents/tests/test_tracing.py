"""One request is one trace, even when a person interrupts it and workers change."""

import json
import logging
from datetime import timedelta

import httpx
import pytest
from conftest import ScriptedModel, calls, says
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from prometheus_client import REGISTRY
from scripts import AFTER_APPROVAL
from test_service import _until_approval, service  # noqa: F401  (a fixture)

from app import tracing, worker
from app.gateway import Gateway

EXPORTER = InMemorySpanExporter()
CALLER = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"


@pytest.fixture
def spans():
    if not isinstance(trace.get_tracer_provider(), TracerProvider):
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(EXPORTER))
        trace.set_tracer_provider(provider)
    EXPORTER.clear()
    return EXPORTER.get_finished_spans


def metric(name, **labels):
    return REGISTRY.get_sample_value(name, labels) or 0


async def test_a_run_with_an_approval_is_one_trace(spans, service):  # noqa: F811
    service.api.headers["traceparent"] = CALLER
    _, approval = await _until_approval(service)
    del service.api.headers["traceparent"]
    await service.api.post(f"/approvals/{approval['id']}", json={"decision": "approve"})
    await service.work(*AFTER_APPROVAL)

    trace_id = int(CALLER.split("-")[1], 16)
    found = [span for span in spans() if span.context.trace_id == trace_id]
    by_id = {span.context.span_id: span for span in found}

    def path(span):
        parent = by_id.get(span.parent.span_id) if span.parent else None
        return [*path(parent), span.name] if parent else [span.name]

    paths = [path(span) for span in found]
    assert ["POST /runs", "agent run", "researcher", "rag_search"] in paths
    assert ["POST /runs", "agent run", "supervisor", "ask the model"] in paths
    assert ["POST /runs", "agent run", "execute", "send_email"] in paths
    assert ["POST /runs", "agent run", "wait for a person"] in paths
    assert not [span.name for span in found if not span.status.is_ok and span.events]


async def test_a_run_is_measured_once_and_without_the_wait(service):  # noqa: F811
    done = metric("agents_runs_total", status="completed")
    asked = metric("agents_approvals_requested_total", action="send_email")
    decided = metric("agents_approval_wait_seconds_count", decision="approved")
    seconds = metric("agents_run_seconds_sum")
    run_id, approval = await _until_approval(service)
    hour = timedelta(hours=1).total_seconds()
    for table in ("runs", "approvals"):  # as if the person took an hour
        await service.sql(f"UPDATE {table} SET created_at = created_at - interval '1 hour'")
    await service.api.post(f"/approvals/{approval['id']}", json={"decision": "approve"})
    assert metric("agents_approval_wait_seconds_sum", decision="approved") > hour
    await service.work(*AFTER_APPROVAL)
    service.queue.append(run_id)
    await service.work()  # delivered once too often

    assert metric("agents_runs_total", status="completed") == done + 1
    assert metric("agents_approvals_requested_total", action="send_email") == asked + 1
    assert metric("agents_approval_wait_seconds_count", decision="approved") == decided + 1
    assert metric("agents_run_seconds_sum") - seconds < 60
    assert "agents_approval_wait_seconds" in (await service.api.get("/metrics")).text


@pytest.mark.parametrize(("retries", "counter"), [(0, "agents_run_retries_total"), (3, None)])
def test_a_run_counts_as_failed_when_it_is_given_up(monkeypatch, retries, counter):
    async def fails(*_):
        return "failed"

    def values():
        return metric("agents_run_retries_total"), metric("agents_runs_total", status="failed")

    monkeypatch.setattr(worker, "advance", fails)
    monkeypatch.setattr(worker.advance_run, "retry", lambda **_: RuntimeError("again"))
    before = values()
    worker.advance_run.push_request(retries=retries)
    try:
        with pytest.raises(RuntimeError):
            worker.advance_run.run("6a0a1f39-0f39-4f6e-8d0e-0d6f3c1b2a10")
    finally:
        worker.advance_run.pop_request()
    after = values()
    assert (after[0] - before[0], after[1] - before[1]) == ((1, 0) if counter else (0, 1))


async def test_the_gateway_is_told_which_trace_it_belongs_to(spans):
    sent = []

    def handle(request):
        sent.append(request.headers["traceparent"])
        choice = {"message": says("Hi"), "finish_reason": "stop"}
        return httpx.Response(200, json={"choices": [choice]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        with tracing.tracer.start_as_current_span("test") as span:
            await Gateway(client, "http://gateway", "key", "smart", 0).chat([], [])
    assert format(span.get_span_context().trace_id, "032x") in sent[0]


async def test_agents_never_get_a_saved_answer():
    sent = []

    def handle(request):
        sent.append(request.headers["cache-control"])
        choice = {"message": says("Hi"), "finish_reason": "stop"}
        return httpx.Response(200, json={"choices": [choice]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        await Gateway(client, "http://gateway", "key", "smart", 0).chat([], [])
    assert sent == ["no-store"]


async def test_a_failed_tool_shows_in_the_trace_and_the_time(spans):
    from conftest import make_run

    from app.loop import run_agent
    from app.tools.rag_search import rag_search

    refuse = httpx.MockTransport(lambda _: httpx.Response(400, json={"detail": "no"}))
    async with httpx.AsyncClient(transport=refuse) as client:
        tool = rag_search(client, "http://rag", 0)
        model = ScriptedModel(calls(("rag_search", {"question": "What?"})), says("Unknown"))
        await run_agent(make_run(model), "researcher", "", "", [tool])
    [failed] = [span for span in spans() if span.name == "rag_search"]
    assert failed.status.status_code == trace.StatusCode.ERROR


def test_logs_are_json_with_the_trace_id(spans):
    record = logging.LogRecord("agents", logging.INFO, "", 0, "run %s", ("7",), None)
    line = json.loads(tracing.JsonFormatter().format(record))
    assert (line["message"], line["level"], "trace_id" in line) == ("run 7", "INFO", False)
    with tracing.tracer.start_as_current_span("test") as span:
        line = json.loads(tracing.JsonFormatter().format(record))
    assert int(line["trace_id"], 16) == span.get_span_context().trace_id
