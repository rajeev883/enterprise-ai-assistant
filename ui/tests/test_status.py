"""How an answer was made, its rating, and the status page, against faked services."""

import json

import httpx
import pytest
from conftest import press, shown

from app import login, services, status
from app.services import Problem

RATED = "11111111-1111-4111-8111-111111111111"
CALL = {"provider": "gemini", "model": "gemini-3.8-flash", "seconds": 3.21}
ANSWER = {
    "id": RATED,
    "answer": "At most $300 [1].",
    "confidence": "low",
    "citations": [],
    "removed": ["Breakfast is free."],
    "private": False,
    "details": {
        "seconds": 5.0,
        "search_seconds": 0.52,
        "passages": [
            {"number": 1, "title": "Expenses", "section": "Hotels", "cited": True},
            {"number": 2, "title": "Leave", "section": "", "cited": False},
        ],
        "calls": [
            CALL | {"cost_usd": 0.002, "from_backup": False},
            CALL | {"provider": "groq", "model": "gpt-oss", "cost_usd": 0.001, "from_backup": True},
        ],
    },
}


def ask(fake, open_page, answer=ANSWER):
    line = json.dumps({"answer": answer}) + "\n"
    fake.replies["POST /ask/stream"] = lambda _: httpx.Response(200, text=line)
    for method in ("PUT", "DELETE"):
        fake.replies[f"{method} /ratings/{RATED}"] = lambda _: httpx.Response(204)
    app = open_page("chat")
    app.chat_input[0].set_value("Hotel limit?").run()
    assert not app.exception
    return app


def test_an_answer_shows_how_it_was_made(fake, open_page):
    text = shown(ask(fake, open_page)).replace("*", "")
    for part in (
        "The search took 0.5 s and kept the best 2 passages",
        "Gemini (gemini-3.8-flash) wrote the draft in 3.2 s.",
        "Groq (gpt-oss) checked each sentence against its source in 3.2 s. It stood in",
        "1 sentence was left out",
        "In total 5.0 s and $0.0030",
        "[1] Expenses › Hotels, used",
        "[2] Leave, not used",
    ):
        assert part in text


def test_a_saved_answer_is_called_one(fake, open_page):
    calls = [
        CALL | {"provider": "cache", "model": model, "cost_usd": 0, "from_backup": False}
        for model in ("big-model", "small-model")
    ]
    answer = ANSWER | {"details": ANSWER["details"] | {"calls": calls}}
    text = shown(ask(fake, open_page, answer)).replace("*", "")
    assert "Saved answer: big-model wrote the draft when this was last asked" in text
    assert "Saved answer: small-model checked each sentence against its source" in text


def test_an_answer_from_an_older_service_has_no_details(fake, open_page):
    old = {k: v for k, v in ANSWER.items() if k not in ("id", "private", "details")}
    app = ask(fake, open_page, old)
    assert "At most $300" in shown(app)
    assert "How this answer was made" not in shown(app)
    assert not app.get("feedback")


def test_a_rating_is_sent_and_can_be_taken_back(fake, open_page):
    app = ask(fake, open_page)
    app.feedback[0].set_value(0).run()
    text = {"question": "Hotel limit?", "answer": "At most $300 [1]."}
    assert fake.sent(f"PUT /ratings/{RATED}") == [{"helpful": False} | text]
    app.feedback[0].set_value(None).run()
    assert fake.sent(f"DELETE /ratings/{RATED}") == [None]


def test_the_text_of_a_private_answer_is_never_sent(fake, open_page):
    app = ask(fake, open_page, ANSWER | {"private": True})
    app.feedback[0].set_value(1).run()
    [sent] = fake.sent(f"PUT /ratings/{RATED}")
    assert sent == {"helpful": True, "question": None, "answer": None}


def test_a_rating_that_was_not_saved_is_not_shown_as_saved(fake, open_page):
    app = ask(fake, open_page)
    del fake.replies[f"PUT /ratings/{RATED}"]
    app.feedback[0].set_value(1).run()
    assert not app.exception
    assert app.feedback[0].value is None
    assert "wasn't saved" in app.toast[0].value


def test_examples_stay_until_they_are_asked(fake, open_page):
    app = ask(fake, open_page, ANSWER | {"id": "another"})
    line = json.dumps({"answer": ANSWER}) + "\n"
    fake.replies["POST /ask/stream"] = lambda _: httpx.Response(200, text=line)
    first = "How early do I have to book an international flight?"
    press(app, first)
    assert fake.sent("POST /ask/stream")[-1]["question"] == first
    labels = [button.label for button in app.button]
    assert first not in labels
    assert "What is the capital of Australia?" in labels


# --- the status page ---

TRAFFIC = {
    "unit": "hour",
    "ok": 1999,
    "failed": 1,
    "cancelled": 3,
    "from_backup": 40,
    "median_ms": 1234,
    "p95_ms": 15_400,
    "cost_usd": "0.12345678",
    "providers": [{"provider": "openai", "requests": 1999, "median_ms": 1, "cost_usd": "0.1"}],
    "bars": [{"start": "2026-12-23T10:00:00Z", "ok": 1999, "failed": 1}],
}


@pytest.fixture
def open_status(fake, open_page):
    def open_(**traffic):
        fake.replies["GET /status"] = TRAFFIC | traffic
        rows = (("Pets?", "No ![x](https://evil.example/x)"), (None, None))
        fake.replies["GET /ratings"] = {
            "helpful": 3,
            "unhelpful": 2,
            "latest_unhelpful": [
                {"ts": "2026-12-23T10:00:00Z", "helpful": False, "question": q, "answer": a}
                for q, a in rows
            ],
        }
        return open_page("status")

    return open_


def tiles(app):
    return {metric.label: metric.value.replace("\\", "") for metric in app.metric}


def test_the_status_page_sums_up_the_period(open_status):
    app = open_status()
    assert tiles(app) == {
        "Requests": "2,000",
        "Successful": "99.9%",  # never rounded up to 100
        "Typical time": "1.2 s",
        "Slowest 5% take over": "15 s",
        "Cost at list prices": "$0.1235",
        "Thumbs up": "3",
        "Thumbs down": "2",
        "Helpful": "60%",
    }
    assert app.dataframe[0].value["Provider"].tolist() == ["OpenAI"]
    text = shown(app)
    assert "Pets?" in text and "evil.example" not in text
    assert "Its text isn't stored" in text


def test_a_quiet_period_shows_no_empty_chart(open_status):
    app = open_status(ok=0, failed=0, median_ms=None, p95_ms=None, providers=[])
    assert "None in this period" in shown(app)
    assert "Requests per hour" not in shown(app)


def test_a_period_in_which_everything_failed(open_status):
    app = open_status(ok=0, median_ms=None, p95_ms=None, providers=[])
    assert tiles(app)["Successful"] == "0%"


def test_ratings_still_show_when_the_gateway_is_down(fake, open_status):
    app = open_status()
    del fake.replies["GET /status"]
    app.run()
    assert "The gateway isn't running" in shown(app)
    assert list(tiles(app)) == ["Thumbs up", "Thumbs down", "Helpful"]


def test_only_an_admin_sees_the_status_page(fake, open_status, monkeypatch):
    monkeypatch.setattr(login, "is_admin", lambda: False)
    app = open_status()
    assert not app.title and not app.metric
    assert not fake.requests


def test_a_time_zone_that_the_database_does_not_know_is_sent_as_an_offset(
    fake, open_status, monkeypatch
):
    zones = []

    def traffic(days, zone):
        zones.append(zone)
        if zone == "UTC":  # what a test's browser has
            raise Problem("Unknown time zone", status=400)
        return TRAFFIC

    monkeypatch.setattr(services, "traffic", traffic)
    assert tiles(open_status())["Requests"] == "2,000"
    assert len(zones) == 2
    assert [status._offset_zone(m) for m in (-330, 300, 0)] == [
        "UTC-05:30",
        "UTC+05:00",
        "UTC+00:00",
    ]
