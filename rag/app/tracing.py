"""OpenTelemetry tracing, and JSON logs that carry the id of their trace.

This file is the same in the gateway, the RAG service and the agent service. They are
built separately, so they can't share a module. CI checks that the copies match.

Spans hold names, numbers and times. They never hold questions, prompts or answers.
"""

import json
import logging
from collections.abc import Mapping
from datetime import UTC, datetime

from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.propagate import extract, inject
from opentelemetry.sdk.resources import SERVICE_NAME, Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

tracer = trace.get_tracer("enterprise-ai-assistant")
_started: list[TracerProvider] = []


def start(service: str, env: Mapping[str, str]) -> None:
    """Send spans to OTEL_EXPORTER_OTLP_ENDPOINT. Without it, nothing is recorded."""
    endpoint = env.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip().rstrip("/")
    if not endpoint:
        return
    # The trace viewer is optional and often not running. Spans are then dropped, and
    # an error every few seconds would only bury the logs that matter.
    logging.getLogger("opentelemetry.exporter.otlp.proto.http").setLevel(logging.CRITICAL)
    provider = TracerProvider(resource=Resource.create({SERVICE_NAME: service}))
    exporter = OTLPSpanExporter(endpoint=f"{endpoint}/v1/traces", timeout=3)
    # Sends in the background, so a slow viewer never slows down a request.
    provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    _started.append(provider)


def stop() -> None:
    """Send what is still waiting."""
    while _started:
        _started.pop().shutdown()


def trace_requests(app: FastAPI) -> None:
    """One span per request, inside the caller's trace if it sent one."""
    FastAPIInstrumentor.instrument_app(
        app, excluded_urls="/health,/metrics", exclude_spans=["receive", "send"]
    )


def headers() -> dict[str, str]:
    """Add these to a call, so that the other service joins the current trace."""
    carrier: dict[str, str] = {}
    inject(carrier)
    return carrier


def joined(traceparent: str | None) -> Context:
    """Carry on a trace from a saved `traceparent` header."""
    return extract({"traceparent": traceparent} if traceparent else {})


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        line = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        context = trace.get_current_span().get_span_context()
        if context.trace_flags.sampled:
            line["trace_id"] = trace.format_trace_id(context.trace_id)
        if record.exc_info:
            line["exception"] = self.formatException(record.exc_info)
        return json.dumps(line, ensure_ascii=False)


def start_logs(level: str) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=level, handlers=[handler])
    # httpx logs every request URL at INFO, which is noise here.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    # Uvicorn brings its own plain-text handlers.
    for name in ("uvicorn", "uvicorn.access"):
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.propagate = True
