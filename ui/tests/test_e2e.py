"""The UI against the real services: gateway, document search, agents and worker. Only the
model is a stand-in (fake_model.py). Runs when E2E is set, as CI does."""

import os
import time

import pytest
from conftest import press, shown

from app import live, services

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

    # CI has Prometheus too. It refuses a query that isn't valid.
    for lines in (*live._COUNTS.values(), live._TIMES):
        live._rows(lines, int(time.time()) - 3600, int(time.time()), 120)

    tasks = open_page("tasks")
    assert "Done" in shown(tasks)
    assert services.memory()["preferences"] == {"reply_length": "short"}


# Its table of contents is missing, which PDF readers can do without.
PDF = b"""%PDF-1.4
1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj
2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj
3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 5 0 R
/Resources << /Font << /F1 4 0 R >> >> >> endobj
4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj
5 0 obj << /Length 73 >> stream
BT /F1 12 Tf 72 720 Td (My hotel in Oslo costs 300 dollars a night.) Tj ET
endstream endobj
trailer << /Size 6 /Root 1 0 R >>
startxref
0
%%EOF
"""


def test_an_own_pdf_is_searched_and_deleted(open_page):
    passages = services.passage_count()
    app = open_page("uploads")
    app.file_uploader[0].set_value(("My trip.pdf", PDF, "application/pdf")).run()
    assert not app.exception
    assert "My trip.pdf" in shown(app), shown(app)
    app.chat_input[0].set_value("What does my hotel cost?").run()
    text = shown(app)
    assert "[1] My trip" in text and "My hotel in Oslo" in text, text
    assert services.passage_count() == passages  # the shared documents stay as they were
    press(app, "Delete")
    assert services.uploads()["files"] == []


def until(app, text, seconds=90):
    """A browser polls by itself. A test has to run the page again."""
    deadline = time.monotonic() + seconds
    while text not in shown(app):
        assert time.monotonic() < deadline, shown(app)
        time.sleep(1)
        app.run()
        assert not app.exception
