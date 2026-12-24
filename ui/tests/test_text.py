import time

import pytest

from app import services
from app.steps import activity, lines
from app.text import _marked, formatted, plain


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("![x](https://evil.example/?q=secret) ok", "x ok"),
        ("[Click](https://evil.example) ok", "Click ok"),
        ("From $300 to $420", r"From \$300 to \$420"),
        ("# Big\n- **item** [1]", "**Big**\n- **item** [1]"),
    ],
)
def test_untrusted_text_keeps_only_simple_formatting(text, expected):
    assert formatted(text) == expected


@pytest.mark.parametrize(
    "text", ["![a [b]](https://evil.example)", "![a][b]\n\n[b]: https://evil.example/x.png"]
)
def test_odd_images_are_not_loaded(text):
    result = formatted(text)
    assert "![" not in result
    assert "](" not in result
    assert "]:" not in result


def test_only_the_numbers_of_real_sources_are_marked():
    text = "At most 3 [1][2]. See `rows[1]` and [2026]."
    assert _marked(text, {1}) == (
        r"At most 3 :yellow-background[\[1\]][2]. See `rows[1]` and [2026]."
    )


def test_plain_text_has_no_formatting():
    assert plain("a *b* [c](d)\n$1") == r"a \*b\* \[c\]\(d\) \$1"


@pytest.mark.parametrize(
    ("detail", "status", "retry_after", "title", "advice"),
    [
        ("LLM gateway: Slow", 429, "7", "limit is reached", "in 8 seconds"),
        ("LLM gateway: Slow", 429, "864", "limit is reached", "in 14 minutes"),
        ("LLM gateway: Slow", 429, "36000", "limit is reached", "in about 10 hours"),
        ("All providers failed. groq returned HTTP 429: x", 502, None, "limit is", "a minute"),
        ("This team's monthly budget is used up", None, None, "budget is used up", "Admin"),
        ("Set GATEWAY_API_KEY in .env", 503, None, "no working key", "Admin"),
        ("All providers failed. groq returned HTTP 500", 502, None, "No AI model", ".env"),
        ("subject: String should have at least 1 character", 400, None, "subject:", ""),
    ],
)
def test_errors_say_what_to_do(detail, status, retry_after, title, advice):
    problem = services.explain(detail, status, retry_after)
    assert title in problem.title
    assert advice in problem.advice


def step(agent, type_, **payload):
    return {"agent": agent, "type": type_, "payload": payload}


def tool(agent, name, arguments="{}", **result):
    return step(agent, "tool", tool=name, arguments=arguments, result=result)


@pytest.mark.parametrize(
    ("last", "now"),
    [
        (step("memory", "decision", preferences={}, notes=[]), "Planning the next step"),
        (tool("supervisor", "research"), "Researching"),
        (tool("supervisor", "write"), "Drafting"),
        (tool("writer", "style_lookup"), "Drafting"),
        (tool("writer", "draft_email"), "Reviewing"),
        (tool("reviewer", "policy_check"), "Reviewing"),
        (tool("reviewer", "submit_review"), "Planning the next step"),
        (tool("supervisor", "finish"), "Finishing"),
    ],
)
def test_what_the_agents_do_now(last, now):
    assert activity([last, step("x", "model")]) == now


def test_steps_survive_what_a_model_may_write():
    found = lines(
        [
            step("researcher", "model", reply={}),
            tool("researcher", "rag_search", "not json", found=False),
            tool("researcher", "rag_search", '["a list"]', found=True),
            tool("actor", "send_email", '{"to": "x"}', error={"type": "a", "message": "Not *ok*"}),
            step("system", "error", message="Out of tokens"),
            step("memory", "error", message="x"),
        ]
    )
    assert len(found) == 5
    assert r"Not \*ok\*" in found[2].text
    assert "Out of tokens" in found[3].text


@pytest.mark.parametrize(
    "text",
    ["![" * 50_000, "[" * 100_000, "[a](" * 25_000, "# a" + " " * 100_000 + "b", "# " * 50_000],
)
def test_no_text_can_keep_the_site_busy(text):
    """One slow text would hold up everyone, because all pages share one process."""
    started = time.monotonic()
    formatted(text)
    assert time.monotonic() - started < 2


def test_what_a_provider_said_is_only_for_the_admin():
    problem = services.explain("LLM gateway: groq returned HTTP 400: organization org_123", 502)
    assert "org_123" not in problem.title + problem.advice
    assert "org_123" in problem.detail
