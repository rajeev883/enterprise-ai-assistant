"""Prometheus metrics, served at /metrics."""

from prometheus_client import Counter, Gauge, Histogram

from app.auth import Caller
from app.breaker import CircuitBreaker
from app.budgets import UsageRecord

# LLM answers take from a fraction of a second to minutes.
_ANSWER_BUCKETS = (0.1, 0.15, 0.2, 0.25, 0.3, 0.4, 0.5, 0.75, 1, 1.5, 2, 3, 5, 10, 20, 30, 60, 120)
# The gateway's own work takes milliseconds.
_OVERHEAD_BUCKETS = (0.002, 0.005, 0.01, 0.015, 0.02, 0.03, 0.05, 0.1, 0.25, 0.5, 1, 5)

REQUESTS = Counter(
    "gateway_requests",
    "Chat requests. The provider is 'none' if no provider served the request.",
    ["team", "provider", "status"],
)
LATENCY = Histogram(
    "gateway_request_seconds",
    "Time from receiving a request to the end of its answer",
    ["provider"],
    buckets=_ANSWER_BUCKETS,
)
TIME_TO_FIRST_TOKEN = Histogram(
    "gateway_time_to_first_token_seconds",
    "Time from receiving a streamed request to its first token",
    ["provider"],
    buckets=_ANSWER_BUCKETS,
)
OVERHEAD = Histogram(
    "gateway_overhead_seconds",
    "Time the gateway added: everything except waiting for providers",
    buckets=_OVERHEAD_BUCKETS,
)
TOKENS = Counter(
    "gateway_tokens", "LLM tokens, by direction (input, output)", ["team", "direction"]
)
COST = Counter("gateway_cost_usd", "Cost in USD", ["team"])
FALLBACKS = Counter(
    "gateway_fallbacks", "Requests served by a provider that wasn't the first choice", ["provider"]
)
CIRCUIT_STATE = Gauge(
    "gateway_circuit_state",
    "Circuit breaker state: 0 closed, 1 half-open, 2 open",
    ["provider"],
)


def observe_request(record: UsageRecord, seconds: float) -> None:
    team = record.caller.team_name
    provider = record.route.provider.name if record.route else "none"
    REQUESTS.labels(team, provider, record.status).inc()
    if record.route is None:
        return

    LATENCY.labels(provider).observe(seconds)
    before_answer = seconds
    if record.first_token_at is not None:
        before_answer = record.first_token_at - record.started
        TIME_TO_FIRST_TOKEN.labels(provider).observe(before_answer)
    OVERHEAD.observe(max(0.0, before_answer - record.route.provider_seconds))

    usage = record.billable_usage()
    TOKENS.labels(team, "input").inc(usage.input_tokens)
    TOKENS.labels(team, "output").inc(usage.output_tokens)
    COST.labels(team).inc(float(record.cost_usd))
    if record.route.is_fallback:
        FALLBACKS.labels(provider).inc()


def observe_refusal(caller: Caller, status: str) -> None:
    REQUESTS.labels(caller.team_name, "none", status).inc()


async def refresh_circuit_state(breaker: CircuitBreaker, providers: list[str]) -> None:
    """Read at scrape time, because another gateway instance may have changed it."""
    for provider in providers:
        CIRCUIT_STATE.labels(provider).set(await breaker.state(provider))
