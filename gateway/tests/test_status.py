"""The numbers behind the status page. Each test has the usage log to itself."""

import httpx
import openai
import pytest
from harness import running_gateway

MESSAGES = [{"role": "user", "content": "Hi"}]


@pytest.fixture
def gateway():
    with running_gateway() as running:
        yield running


def status(gateway, **params):
    return httpx.get(f"{gateway.url}/status", params=params)


def add(gateway, team_id, ago, provider="fake", latency_ms=100, status="ok"):
    gateway.query(
        """
        INSERT INTO usage_logs (ts, team_id, key_id, alias, provider, input_tokens,
            output_tokens, cost_usd, latency_ms, status, fallback_used)
        SELECT now() - $2::text::interval, $1, id, 'smart', $3, 1, 1, 0.5, $4, $5, false
        FROM api_keys WHERE team_id = $1
        """,
        team_id,
        ago,
        provider,
        latency_ms,
        status,
    )


def test_real_requests_are_counted_by_the_provider_that_answered(gateway):
    team_id, key = gateway.new_team()
    sdk = gateway.sdk(key)
    for model in ("ok", "ok", "down-then-ok"):
        sdk.chat.completions.create(model=model, messages=MESSAGES)
    with pytest.raises(openai.InternalServerError):
        sdk.chat.completions.create(model="down", messages=MESSAGES)
    found = status(gateway).json()
    assert (found["ok"], found["failed"], found["from_backup"]) == (3, 1, 1)
    assert [(p["provider"], p["requests"]) for p in found["providers"]] == [
        ("fake", 2),
        ("backup", 1),
    ]
    assert float(found["cost_usd"]) == pytest.approx(0.021)


def test_an_empty_period_has_no_times_but_all_its_bars(gateway):
    found = status(gateway).json()
    assert (found["ok"], found["median_ms"], found["providers"]) == (0, None, [])
    assert len(found["bars"]) == 24
    assert len(status(gateway, days=30).json()["bars"]) == 30


def test_only_the_chosen_period_counts(gateway):
    team_id, _ = gateway.new_team()
    for latency_ms in (100, 200, 900):
        add(gateway, team_id, "1 minute", latency_ms=latency_ms)
    add(gateway, team_id, "1 minute", latency_ms=9000, status="error", provider=None)
    add(gateway, team_id, "1 minute", status="cancelled")
    add(gateway, team_id, "3 days")
    add(gateway, team_id, "20 days")

    day, week, month = (status(gateway, days=days).json() for days in (1, 7, 30))
    assert (day["ok"], day["failed"], day["cancelled"]) == (3, 1, 1)
    assert day["median_ms"] == 200  # a failure's time says nothing about an answer's
    assert (week["ok"], month["ok"]) == (4, 5)
    for found in (day, week, month):
        assert sum(bar["ok"] for bar in found["bars"]) == found["ok"]
        assert sum(bar["failed"] for bar in found["bars"]) == found["failed"]


@pytest.mark.parametrize("zone", ["Asia/Kolkata", "America/New_York", "UTC", "UTC-05:30"])
def test_days_start_at_midnight_where_the_reader_is(gateway, zone):
    bars = status(gateway, days=7, timezone=zone).json()["bars"]
    [row] = gateway.query(
        "SELECT date_trunc('day', now(), $1) = $2::text::timestamptz AS same",
        zone,
        bars[-1]["start"],
    )
    assert row["same"]
    assert len(bars) == 7


def test_an_offset_counts_as_postgres_does(gateway):
    named, offset = (
        status(gateway, days=7, timezone=zone).json()["bars"]
        for zone in ("Asia/Kolkata", "UTC-05:30")
    )
    assert named == offset


def test_bad_choices_are_refused(gateway):
    assert status(gateway, days=0).status_code == 400
    assert status(gateway, timezone="Mars/Base").status_code == 400
