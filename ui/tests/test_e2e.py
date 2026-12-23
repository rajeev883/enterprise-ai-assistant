"""The UI against the real services: gateway, document search, agents and worker. Only the
model is a stand-in (fake_model.py). Runs when E2E is set, as CI does."""

import os
import time

import pytest
from conftest import press, shown

from app import services

pytestmark = pytest.mark.skipif(not os.environ.get("E2E"), reason="needs all services")


def test_from_question_to_sent_email(open_page):
    app = open_page("chat")
    app.chat_input[0].set_value("What do hotels cost?").run()
    assert "Hotels cost at most $300 a night" in shown(app), shown(app)
    assert "Breakfast is always free" in shown(app)  # among what was left out

    assert "wrote the draft in" in shown(app)
    app.feedback[0].set_value(0).run()
    status = open_page("status")
    tiles = {metric.label: metric.value for metric in status.metric}
    assert tiles["Thumbs down"] == "1", shown(status)
    assert int(tiles["Requests"]) >= 2

    app.segmented_control[0].set_value("Give the agents a task").run()
    app.chat_input[0].set_value("Read ticket 1001 and send Dana a short reply").run()
    until(app, "Send this email?")
    press(app, "Approve and send")
    until(app, "I sent Dana an email")

    tasks = open_page("tasks")
    assert "Done" in shown(tasks)
    assert services.memory()["preferences"] == {"reply_length": "short"}


def until(app, text, seconds=90):
    """A browser polls by itself. A test has to run the page again."""
    deadline = time.monotonic() + seconds
    while text not in shown(app):
        assert time.monotonic() < deadline, shown(app)
        time.sleep(1)
        app.run()
        assert not app.exception
