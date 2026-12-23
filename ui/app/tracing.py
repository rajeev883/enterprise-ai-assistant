"""Starts a trace when a person asks something. The services add their steps to it."""

import os
from collections.abc import Iterator
from contextlib import contextmanager

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.propagate import inject
from opentelemetry.sdk.resources import SERVICE_NAME, Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

tracer = trace.get_tracer("enterprise-ai-assistant")

# Tells a service not to record a call. The last two digits are the "record this" flag.
# The pages ask for a run's state every two seconds, which would bury the real traces.
UNTRACED = {"traceparent": f"00-{1:032x}-{1:016x}-00"}


@contextmanager
def action(name: str) -> Iterator[dict[str, str]]:
    """Record what a person did. Gives the headers that let a service join the trace.

    The span isn't made the current one, because the live answer is a generator, and
    Streamlit may close it from another thread."""
    span = tracer.start_span(name)
    headers: dict[str, str] = {}
    inject(headers, trace.set_span_in_context(span))
    try:
        yield headers
    except Exception as exc:
        span.set_status(trace.StatusCode.ERROR, str(exc))
        raise
    finally:
        span.end()


def start(endpoint: str) -> None:
    provider = TracerProvider(resource=Resource.create({SERVICE_NAME: "ui"}))
    exporter = OTLPSpanExporter(endpoint=f"{endpoint.rstrip('/')}/v1/traces", timeout=3)
    provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)


# Streamlit runs pages again and again but imports this module once.
if _endpoint := os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip():
    start(_endpoint)
