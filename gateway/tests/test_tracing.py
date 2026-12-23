"""What a trace shows about a request to the gateway."""

import time

import httpx
import openai
import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from test_metrics import scrape

MESSAGES = [{"role": "user", "content": "A secret question"}]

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


def named(spans, name):
    # The server ends a request's span just after the caller has its answer.
    deadline = time.monotonic() + 5
    while not (found := [span for span in spans() if span.name == name]):
        assert time.monotonic() < deadline, [span.name for span in spans()]
        time.sleep(0.01)
    return found


def test_a_trace_shows_the_failed_provider_and_the_one_that_answered(gateway, spans):
    _, key = gateway.new_team()
    sdk = gateway.sdk(key)
    sdk.chat.completions.create(model="down-then-ok", messages=MESSAGES, extra_headers=CALLER)
    [request] = named(spans, "POST /v1/chat/completions")
    assert format(request.context.trace_id, "032x") == TRACE_ID
    assert request.attributes["gen_ai.provider.name"] == "backup"
    assert request.attributes["gateway.fallback"] is True
    assert request.attributes["gateway.cost_usd"] == pytest.approx(0.007)
    failed, answered = named(spans, "fake down"), named(spans, "backup ok")
    assert {span.status.status_code for span in failed} == {trace.StatusCode.ERROR}
    assert answered[0].status.is_ok
    assert all(span.parent.span_id == request.context.span_id for span in failed + answered)
    assert "secret" not in str([(span.attributes, span.events) for span in spans()])


def test_a_stream_is_traced_to_its_end(gateway, spans):
    _, key = gateway.new_team()
    list(gateway.sdk(key).chat.completions.create(model="ok", messages=MESSAGES, stream=True))
    [request] = named(spans, "POST /v1/chat/completions")
    [rest] = named(spans, "fake ok: after the first token")
    assert rest.parent.span_id == request.context.span_id
    assert rest.end_time - rest.start_time > 0.4e9  # the fake pauses for half a second
    assert request.attributes["gen_ai.usage.output_tokens"] == 2


def test_a_caller_that_leaves_ends_the_spans_without_an_error(gateway, spans, caplog):
    _, key = gateway.new_team()
    stream = gateway.sdk(key).chat.completions.create(
        model="endless", messages=MESSAGES, stream=True
    )
    next(iter(stream))
    stream.close()
    named(spans, "fake endless: after the first token")
    named(spans, "POST /v1/chat/completions")
    assert "detach" not in caplog.text


def test_health_checks_and_untraced_calls_are_left_out(gateway, spans):
    _, key = gateway.new_team()
    EXPORTER.clear()
    httpx.get(f"{gateway.url}/health")
    httpx.get(f"{gateway.url}/metrics")
    with pytest.raises(openai.NotFoundError):
        gateway.sdk(key).chat.completions.create(
            model="unknown", messages=MESSAGES, extra_headers=UNTRACED
        )
    time.sleep(0.1)
    assert spans() == ()


def test_spend_is_shown_next_to_the_budget(gateway):
    team_id, key = gateway.new_team(budget="5")
    team = gateway.query("SELECT name FROM teams WHERE id = $1", team_id)[0]["name"]
    gateway.sdk(key).chat.completions.create(model="ok", messages=MESSAGES)
    gateway.query(
        "INSERT INTO usage_logs (ts, team_id, key_id, alias, input_tokens, output_tokens, "
        "cost_usd, latency_ms, status, fallback_used) SELECT now() - interval '32 days', team_id, "
        "id, 'ok', 1, 1, 3, 1, 'ok', false FROM api_keys WHERE team_id = $1",
        team_id,
    )
    shown = scrape(gateway)
    assert shown[f'gateway_team_budget_usd{{team="{team}"}}'] == 5
    for period in ("month", "today"):
        spent = shown[f'gateway_team_spent_{period}_usd{{team="{team}"}}']
        assert spent == pytest.approx(0.007)
