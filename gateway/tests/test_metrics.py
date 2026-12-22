import re
import time

import httpx
import openai
import pytest

MESSAGES = [{"role": "user", "content": "Hi"}]


def scrape(gateway) -> dict[str, float]:
    text = httpx.get(f"{gateway.url}/metrics").raise_for_status().text
    return {name: float(value) for name, value in re.findall(r"^([a-z]\S*) (\S+)$", text, re.M)}


def test_requests_are_counted_by_team_provider_and_status(gateway):
    team_id, key = gateway.new_team(rpm=4)
    team = gateway.query("SELECT name FROM teams WHERE id = $1", team_id)[0]["name"]
    before = scrape(gateway)
    sdk = gateway.sdk(key)

    sdk.chat.completions.create(model="ok", messages=MESSAGES)
    sdk.chat.completions.create(model="down-then-ok", messages=MESSAGES)
    list(sdk.chat.completions.create(model="ok", messages=MESSAGES, stream=True))
    with pytest.raises(openai.InternalServerError):
        sdk.chat.completions.create(model="down", messages=MESSAGES)
    with pytest.raises(openai.RateLimitError):
        sdk.chat.completions.create(model="ok", messages=MESSAGES)
    time.sleep(0.2)  # a stream is recorded just after it ends
    after = scrape(gateway)

    def count(provider, status):
        return after[
            f'gateway_requests_total{{provider="{provider}",status="{status}",team="{team}"}}'
        ]

    assert count("fake", "ok") == 2
    assert count("backup", "ok") == 1
    assert count("none", "error") == 1
    assert count("none", "rate_limited") == 1
    assert after[f'gateway_tokens_total{{direction="input",team="{team}"}}'] == 9
    assert after[f'gateway_tokens_total{{direction="output",team="{team}"}}'] == 6
    assert after[f'gateway_cost_usd_total{{team="{team}"}}'] == pytest.approx(0.021)

    def added(name):
        return after[name] - before.get(name, 0)

    assert added('gateway_fallbacks_total{provider="backup"}') == 1
    assert added('gateway_time_to_first_token_seconds_count{provider="fake"}') == 1
    assert added('gateway_request_seconds_count{provider="fake"}') == 2
    assert added("gateway_overhead_seconds_count") == 3
    # The stream took 0.5 s, all of it spent waiting for the provider.
    assert added("gateway_overhead_seconds_sum") < 0.4
    assert after['gateway_circuit_state{provider="fake"}'] == 0


def test_budget_refusals_are_counted(gateway):
    team_id, key = gateway.new_team(budget="0")
    team = gateway.query("SELECT name FROM teams WHERE id = $1", team_id)[0]["name"]
    with pytest.raises(openai.APIStatusError):
        gateway.sdk(key).chat.completions.create(model="ok", messages=MESSAGES)
    name = f'gateway_requests_total{{provider="none",status="budget_exceeded",team="{team}"}}'
    assert scrape(gateway)[name] == 1
