"""Keys, budgets, rate limits and usage, end to end with a real Postgres."""

import time
from decimal import Decimal

import httpx
import openai
import pytest

MESSAGES = [{"role": "user", "content": "Hi"}]
COST = Decimal("0.007")  # of one answer from the fake provider


def ask(sdk, model="ok", **kwargs):
    return sdk.chat.completions.create(model=model, messages=MESSAGES, **kwargs)


def logged(gateway, team_id, count=1):
    """The team's usage rows. A stream's row is written just after it ends."""
    deadline = time.monotonic() + 5
    while True:
        rows = gateway.query("SELECT * FROM usage_logs WHERE team_id = $1 ORDER BY id", team_id)
        if len(rows) >= count or time.monotonic() > deadline:
            assert len(rows) == count
            return rows
        time.sleep(0.02)


def test_requests_without_a_valid_key_get_401(gateway):
    url = f"{gateway.url}/v1/chat/completions"
    body = {"model": "ok", "messages": MESSAGES}
    assert httpx.post(url, json=body).status_code == 401
    assert httpx.get(f"{gateway.url}/v1/models").status_code == 401
    with pytest.raises(openai.AuthenticationError) as caught:
        ask(gateway.sdk("gw_wrong"))
    assert caught.value.code == "invalid_api_key"


def test_a_revoked_key_stops_working_at_once(gateway):
    team_id, key = gateway.new_team()
    ask(gateway.sdk(key))
    second = gateway.admin("POST", f"/teams/{team_id}/keys").json()
    key_id = gateway.query("SELECT min(id) AS id FROM api_keys WHERE team_id = $1", team_id)[0]
    assert gateway.admin("DELETE", f"/keys/{key_id['id']}").status_code == 204
    with pytest.raises(openai.AuthenticationError):
        ask(gateway.sdk(key))
    ask(gateway.sdk(second["key"]))


def test_the_team_list_shows_limits_and_working_keys(gateway):
    team_id, key = gateway.new_team()
    unused = gateway.admin("POST", f"/teams/{team_id}/keys").json()
    revoked = gateway.admin("POST", f"/teams/{team_id}/keys").json()
    gateway.admin("DELETE", f"/keys/{revoked['id']}")
    ask(gateway.sdk(key))
    logged(gateway, team_id)
    response = gateway.admin("GET", "/teams")
    team = next(team for team in response.json() if team["id"] == team_id)
    used, idle = team["keys"]
    assert used["last_used_at"] is not None
    assert (idle["id"], idle["last_used_at"]) == (unused["id"], None)
    assert team["rpm_limit"] > 0
    assert key not in response.text


def test_keys_are_stored_only_as_hashes(gateway):
    team_id, key = gateway.new_team()
    row = gateway.query("SELECT * FROM api_keys WHERE team_id = $1", team_id)[0]
    assert key not in str(dict(row))
    assert len(row["key_hash"]) == 32


def test_usage_row(gateway):
    team_id, key = gateway.new_team()
    ask(gateway.sdk(key), "down-then-ok")
    row = dict(logged(gateway, team_id)[0])
    assert row.pop("latency_ms") >= 0
    for generated in ("id", "ts", "key_id"):
        assert row.pop(generated)
    assert row == {
        "team_id": team_id,
        "alias": "down-then-ok",
        "provider": "backup",
        "model": "ok",
        "input_tokens": 3,
        "output_tokens": 2,
        "cost_usd": COST,
        "ttft_ms": None,
        "status": "ok",
        "fallback_used": True,
    }


def test_stream_usage_has_the_time_to_first_token(gateway):
    team_id, key = gateway.new_team()
    list(ask(gateway.sdk(key), stream=True))
    row = logged(gateway, team_id)[0]
    assert (row["status"], row["cost_usd"]) == ("ok", COST)
    # The fake waits 0.5 s after its first token.
    assert row["ttft_ms"] + 300 < row["latency_ms"]


def test_failed_requests_are_logged_and_cost_nothing(gateway):
    team_id, key = gateway.new_team()
    for stream in (False, True):
        with pytest.raises(openai.InternalServerError):
            ask(gateway.sdk(key), "down", stream=stream)
    for row in logged(gateway, team_id, count=2):
        assert (row["status"], row["provider"], row["cost_usd"]) == ("error", None, 0)


def test_cut_short_answers_are_charged_by_estimate(gateway):
    team_id, key = gateway.new_team()
    with pytest.raises(openai.APIError):
        list(ask(gateway.sdk(key), "breaks", stream=True))
    stream = ask(gateway.sdk(key), "endless", stream=True)
    for chunk in stream:
        if chunk.choices[0].delta.content:
            break
    stream.close()
    rows = logged(gateway, team_id, count=2)
    assert [row["status"] for row in rows] == ["interrupted", "cancelled"]
    # "Hi" is estimated as 1 token and "Hello" as 2.
    assert [(row["input_tokens"], row["output_tokens"]) for row in rows] == [(1, 2), (1, 2)]
    assert all(row["cost_usd"] == Decimal("0.005") for row in rows)


def test_a_team_over_budget_is_blocked_and_others_are_not(gateway):
    team_id, key = gateway.new_team(budget="0.01")
    ask(gateway.sdk(key))
    ask(gateway.sdk(key))  # $0.007 spent so far, still under budget
    with pytest.raises(openai.APIStatusError) as caught:
        ask(gateway.sdk(key))
    assert (caught.value.status_code, caught.value.code) == (402, "budget_exceeded")

    ask(gateway.sdk(gateway.new_team()[1]))

    gateway.admin("PATCH", f"/teams/{team_id}", json={"monthly_budget_usd": "1"})
    ask(gateway.sdk(key))


def test_last_months_spend_does_not_count(gateway):
    team_id, key = gateway.new_team(budget="0.01")
    ask(gateway.sdk(key))
    gateway.query(
        "UPDATE usage_logs SET cost_usd = 5, "
        "ts = date_trunc('month', now(), 'UTC') - interval '1 second' WHERE team_id = $1",
        team_id,
    )
    ask(gateway.sdk(key))


def test_a_team_over_its_request_limit_gets_429(gateway):
    _, key = gateway.new_team(rpm=1)
    ask(gateway.sdk(key))
    with pytest.raises(openai.RateLimitError) as caught:
        ask(gateway.sdk(key))
    assert caught.value.code == "rate_limit_exceeded"
    assert 0 < int(caught.value.response.headers["retry-after"]) <= 60


def test_the_token_limit_counts_what_was_really_used(gateway):
    _, key = gateway.new_team(tpm=4)
    ask(gateway.sdk(key))  # estimated at 1 token, used 5
    with pytest.raises(openai.RateLimitError):
        ask(gateway.sdk(key))


def test_an_unknown_model_does_not_use_up_the_rate_limit(gateway):
    _, key = gateway.new_team(rpm=1)
    with pytest.raises(openai.NotFoundError):
        ask(gateway.sdk(key), "missing")
    ask(gateway.sdk(key))


def test_usage_summary(gateway):
    team_id, key = gateway.new_team(budget="5")
    ask(gateway.sdk(key))
    ask(gateway.sdk(key), "down-then-ok")
    with pytest.raises(openai.APIError):
        ask(gateway.sdk(key), "down")
    summary = {row["team_id"]: row for row in gateway.admin("GET", "/usage").json()}[team_id]
    assert Decimal(summary.pop("cost_usd")) == 2 * COST
    assert Decimal(summary.pop("monthly_budget_usd")) == 5
    del summary["team"], summary["team_id"]
    assert summary == {
        "requests": 3,
        "failed_requests": 1,
        "fallbacks": 1,
        "input_tokens": 6,
        "output_tokens": 4,
    }


def test_admin_endpoints_need_the_admin_key(gateway):
    _, team_key = gateway.new_team()
    for headers in ({}, {"X-Admin-Key": "wrong"}, {"Authorization": f"Bearer {team_key}"}):
        assert httpx.get(f"{gateway.url}/admin/usage", headers=headers).status_code == 401


def test_admin_errors(gateway):
    team = {"name": "twice", "monthly_budget_usd": 1}
    assert gateway.admin("POST", "/teams", json=team).status_code == 201
    assert gateway.admin("POST", "/teams", json=team).status_code == 409
    negative = team | {"name": "x", "monthly_budget_usd": -1}
    assert gateway.admin("POST", "/teams", json=negative).status_code == 400
    assert gateway.admin("PATCH", "/teams/999999", json={}).status_code == 404
    assert gateway.admin("POST", "/teams/999999/keys").status_code == 404
    assert gateway.admin("DELETE", "/keys/999999").status_code == 404
