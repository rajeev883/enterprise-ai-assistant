"""Each page against faked services."""

import json
from datetime import UTC, datetime, timedelta

import httpx
from conftest import press, shown

from app import admin, login
from app.login import Settings

CITATION = {
    "number": 1,
    "title": "Expenses",
    "section": "Hotels",
    "source": "expenses.md",
    "page": None,
    "last_updated": "2026-12-10",
    "url": "javascript:alert(1)",
    "text": "Hotels cost at most $300.",
}
ANSWER = {
    "answer": "At most $300 [1].",
    "confidence": "low",
    "citations": [CITATION],
    "removed": ["Breakfast is free."],
}
EMAIL = {"to": "dana@example.com", "body": "Hi Dana", "subject": "Hotels"}


def ndjson(*events):
    return httpx.Response(200, text="".join(json.dumps(event) + "\n" for event in events))


def run(status, minutes_ago=0.0, **values):
    now = (datetime.now(UTC) - timedelta(minutes=minutes_ago)).isoformat()
    empty = {"output": None, "error": None, "tokens": 10, "cost_usd": "0.001", "steps": []}
    return {"id": "r1", "status": status, "input": "Email Dana", "updated_at": now} | empty | values


def approval(action="send_email", args=None, reason="Check the address"):
    args = args or EMAIL
    return {"id": "a1", "run_id": "r1", "action": action, "args": args, "reason": reason}


def list_run(fake, found):
    fake.replies["GET /runs"] = [
        {"id": "r1", "status": found["status"], "input": "Email Dana"}
        | {"created_at": "2026-12-22T10:00:00Z"}
    ]
    fake.replies["GET /runs/r1"] = found


# --- chat ---


def test_a_question_gets_a_checked_answer_with_its_sources(fake, open_page):
    fake.replies["POST /ask/stream"] = ndjson({"draft": "At most"}, {"answer": ANSWER})
    app = open_page("chat")
    app.chat_input[0].set_value("Hotel limit?").run()
    assert not app.exception
    text = shown(app)
    for part in ("Hotel limit?", "At most $300 [1].", "[1] Expenses › Hotels", "expenses.md"):
        assert part in text
    assert "Breakfast is free." in text  # among what was left out
    assert "Draft." not in text
    assert not app.get("link_button")  # the address isn't a web page
    assert fake.sent("POST /ask/stream") == [{"question": "Hotel limit?", "private": False}]


def test_a_limit_is_explained_and_the_question_can_be_asked_again(fake, open_page):
    error = {"status": 429, "detail": "Slow down", "retry_after": "20"}
    fake.replies["POST /ask/stream"] = ndjson({"draft": "At"}, {"error": error})
    app = open_page("chat")
    app.chat_input[0].set_value("Hotel limit?").run()
    assert "Try again in 21 seconds" in shown(app)
    fake.replies["POST /ask/stream"] = ndjson({"answer": ANSWER})
    press(app, "Try again")
    assert "At most $300" in shown(app)
    assert "21 seconds" not in shown(app)


def test_a_missing_service_says_how_to_start_it(fake, open_page):
    del fake.replies["GET /health"]
    app = open_page("chat")
    assert "Document search isn't running" in shown(app)
    assert "docker compose --profile rag up -d --wait" in shown(app)


def test_an_empty_index_says_how_to_fill_it(fake, open_page):
    fake.replies["GET /health"] = {"passages": 0}
    assert "eval.fetch_corpus" in shown(open_page("chat"))


def test_a_task_is_given_and_approved_in_the_chat(fake, open_page):
    fake.replies["POST /runs"] = {"id": "r1"}
    fake.replies["GET /runs/r1"] = run("waiting")
    fake.replies["GET /approvals"] = [approval()]
    app = open_page("chat")
    app.segmented_control[0].set_value("Give the agents a task").run()
    app.chat_input[0].set_value("Email Dana").run()
    text = shown(app)
    assert "Send this email?" in text
    assert "Check the address" in text
    # Postgres sorts the fields in its own way.
    assert text.index("dana@example.com") < text.index("Hotels") < text.index("Hi Dana")

    def decide(body):
        output = {"answer": "Sent.", "citations": [], "draft": None, "actions": []}
        fake.replies["GET /runs/r1"] = run("completed", output=output)
        fake.replies["GET /approvals"] = []
        return {"id": "r1"}

    fake.replies["POST /approvals/a1"] = decide
    press(app, "Approve and send")
    assert fake.sent("POST /approvals/a1") == [{"decision": "approve", "args": None, "note": ""}]
    assert "Sent." in shown(app)


def test_the_menu_asks_a_question_or_gives_a_task(fake, open_page):
    fake.replies["POST /ask/stream"] = ndjson({"answer": ANSWER})
    fake.replies["POST /runs"] = {"id": "r1"}
    fake.replies["GET /runs/r1"] = run("queued")
    app = open_page("chat")
    [questions] = app.menu_button
    assert len(questions.options) == 10
    questions.click_index(0).run()
    assert not app.exception
    assert len(fake.sent("POST /ask/stream")) == 1
    app.segmented_control[0].set_value("Give the agents a task").run()
    [tasks] = app.menu_button
    assert len(tasks.options) == 5
    tasks.click_index(4).run()
    # The note for the reader isn't part of the task.
    assert fake.sent("POST /runs") == [
        {"message": "Send our hotel price limit to reporter@dailynews.net."}
    ]


def test_a_waiting_task_is_announced_in_the_chat(fake, open_page):
    fake.replies["GET /approvals"] = [approval()]
    app = open_page("chat")
    assert "1 task needs your decision" in shown(app)
    assert "Open Tasks" in [button.label for button in app.button]


# --- approvals and runs, on the tasks page ---


def test_only_changed_fields_are_sent_and_a_refusal_keeps_the_text(fake, open_page):
    list_run(fake, run("waiting"))
    fake.replies["GET /approvals"] = [approval()]
    fake.replies["POST /approvals/a1"] = httpx.Response(
        400, json={"detail": "evil@x.net is not on the list of allowed recipients"}
    )
    app = press(open_page("tasks"), "Edit")
    app.text_input(key="field-a1-to").set_value("evil@x.net")
    press(app, "Approve with my changes")
    [sent] = fake.sent("POST /approvals/a1")
    assert (sent["decision"], sent["args"]) == ("edit", {"to": "evil@x.net"})
    assert "This address isn't allowed" in shown(app)
    assert app.text_input(key="field-a1-to").value == "evil@x.net"


def test_a_rejection_carries_its_reason(fake, open_page):
    list_run(fake, run("waiting"))
    fake.replies["GET /approvals"] = [approval()]
    fake.replies["POST /approvals/a1"] = {}
    app = open_page("tasks")
    app.text_input(key="note-a1").set_value("Not now")
    app.button(key="reject-a1").click().run()
    assert fake.sent("POST /approvals/a1") == [
        {"decision": "reject", "args": None, "note": "Not now"}
    ]


def test_a_question_from_the_agents_needs_an_answer(fake, open_page):
    list_run(fake, run("waiting"))
    args = {"question": "Which Dana?", "answer": ""}
    fake.replies["GET /approvals"] = [approval("ask_human", args)]
    fake.replies["POST /approvals/a1"] = {}
    app = press(open_page("tasks"), "Send answer")
    assert fake.sent("POST /approvals/a1") == []
    app.text_area(key="answer-a1").set_value("The one in sales")
    press(app, "Send answer")
    [sent] = fake.sent("POST /approvals/a1")
    assert (sent["decision"], sent["args"]) == ("edit", {"answer": "The one in sales"})


def test_a_failed_run_is_paused_while_the_worker_may_retry(fake, open_page):
    error = "LLM gateway: groq returned HTTP 429: Slow down"
    list_run(fake, run("failed", minutes_ago=1, error=error))
    assert "tries again by itself" in shown(open_page("tasks"))
    list_run(fake, run("failed", minutes_ago=10, error=error))
    text = shown(open_page("tasks"))
    assert "tries again by itself" not in text
    assert "The AI model's limit is reached" in text


def test_another_task_can_be_opened_from_the_list(fake, open_page):
    output = {"answer": "Closed.", "citations": [], "draft": None, "actions": []}
    list_run(fake, run("waiting"))
    fake.replies["GET /approvals"] = [approval()]
    second = {"id": "r2", "status": "completed", "input": "Close it :red[now]"}
    fake.replies["GET /runs"].insert(0, second | {"created_at": "2026-12-23T10:00:00Z"})
    fake.replies["GET /runs/r2"] = run("completed", output=output) | second
    app = open_page("tasks")
    assert "Send this email?" in shown(app)  # the one that needs a decision comes first
    row = app.button(key="open-r2")
    assert "Done" in row.label and r"\:red\[now\]" in row.label
    row.click().run()
    assert not app.exception
    assert "Closed." in shown(app) and "Send this email?" not in shown(app)


def test_a_draft_that_was_never_sent_is_shown_as_such(fake, open_page):
    draft = {"subject": "Hotels", "body": "Hi Dana"}
    output = {"answer": "Done.", "citations": [], "draft": draft, "actions": []}
    list_run(fake, run("completed", output=output))
    assert "The draft, which was not sent" in shown(open_page("tasks"))
    done = {"action": "send_email", "args": {}, "result": {"sent": "email-1"}}
    list_run(fake, run("completed", output=output | {"actions": [done]}))
    assert "not sent" not in shown(open_page("tasks"))


# --- memory ---


def test_one_memory_is_deleted_at_a_time(fake, open_page):
    memory = {"preferences": {"tone": "warm"}, "notes": [{"id": "n1", "text": "Asked about x"}]}
    fake.replies["GET /memory"] = memory
    fake.replies["DELETE /memory/notes/n1"] = lambda _: httpx.Response(204)
    fake.replies["DELETE /memory/preferences/tone"] = lambda _: httpx.Response(204)
    app = open_page("memory")
    assert "Tone: warm" in shown(app).replace("*", "")
    app.button(key="forget-n1").click().run()
    assert fake.sent("DELETE /memory/notes/n1") == [None]
    assert fake.sent("DELETE /memory/preferences/tone") == []


# --- admin ---


def team(budget="5.00"):
    limits = {"monthly_budget_usd": budget, "rpm_limit": 60, "tpm_limit": 100_000}
    key = {"id": 7, "created_at": "2026-12-22T10:00:00Z", "last_used_at": None}
    return {"id": 1, "name": "raj", "keys": [key]} | limits


def signed_in(fake, open_page, budget="5.00"):
    fake.replies["GET /admin/teams"] = [team(budget)]
    fake.replies["GET /admin/usage"] = []
    app = open_page("admin")
    app.text_input[0].set_value("secret")
    return press(app, "Continue")


def test_a_wrong_admin_key_is_refused(fake, open_page):
    body = {"error": {"message": "Missing or invalid X-Admin-Key header"}}
    fake.replies["GET /admin/teams"] = httpx.Response(401, json=body)
    app = open_page("admin")
    app.text_input[0].set_value("wrong")
    press(app, "Continue")
    assert "That key isn't right" in shown(app)


def test_a_zero_budget_needs_a_confirmation(fake, open_page):
    fake.replies["PATCH /admin/teams/1"] = {}
    app = signed_in(fake, open_page)
    app.number_input(key="budget-1").set_value(0.0).run()
    assert app.button(key="save-1").disabled
    app.checkbox(key="zero-budget-1").check().run()
    app.button(key="save-1").click().run()
    assert fake.sent("PATCH /admin/teams/1") == [
        {"monthly_budget_usd": "0.00", "rpm_limit": 60, "tpm_limit": 100_000}
    ]


def test_a_team_without_budget_stands_out(fake, open_page):
    assert "raj has a budget of $0" in shown(signed_in(fake, open_page, "0.00"))


def test_a_new_team_gets_a_key_that_stays_until_it_is_saved(fake, open_page):
    fake.replies["POST /admin/teams"] = {"id": 2}
    fake.replies["POST /admin/teams/2/keys"] = {"id": 8, "key": "gw_new"}
    app = signed_in(fake, open_page)
    app.text_input(key="new-team").set_value("sales")
    press(app, "Create the team and a key")
    assert "GATEWAY_API_KEY=gw_new" in shown(app)
    assert fake.sent("POST /admin/teams") == [{"name": "sales", "monthly_budget_usd": "5.00"}]
    press(app, "I have saved it")
    assert "gw_new" not in shown(app)


def test_the_admin_page_draws_live_charts(fake, open_page):
    result = [{"metric": {}, "values": [[1000, "3"], [1120, "NaN"]]}]
    fake.replies["GET /api/v1/query_range"] = {"data": {"result": result}}
    app = signed_in(fake, open_page)
    assert len(app.get("vega_lite_chart")) == 4
    assert "NaN" not in str(app.get("vega_lite_chart")[3].proto)
    fake.replies["GET /api/v1/query_range"] = {"data": {"result": []}}
    assert not app.run().exception


def test_without_prometheus_the_admin_page_says_how_to_start_it(fake, open_page):
    text = shown(signed_in(fake, open_page))
    assert "Prometheus isn't running" in text
    assert "docker compose --profile gateway --profile observability up -d --wait" in text
    assert "Teams" in [heading.value for heading in signed_in(fake, open_page).subheader]


def test_the_admin_page_leads_to_the_traces_only_if_they_are_there(fake, open_page):
    fake.replies["GET /api/health"] = {}
    app = signed_in(fake, open_page)
    assert [link.label for link in app.get("link_button")] == ["Open the Grafana dashboards"]
    fake.replies["GET /"] = {}
    links = [link.label for link in app.run().get("link_button")]
    assert links == ["Open the Grafana dashboards", "Open the traces"]


def test_on_a_public_site_the_links_need_a_tunnel(fake, open_page, monkeypatch):
    public = Settings.from_env({"PUBLIC_URL": "https://assistant.example.com"})
    monkeypatch.setattr(login, "settings", public)
    monkeypatch.setattr(admin, "GRAFANA_URL", "http://localhost:3100")
    fake.replies["GET /api/health"] = {}
    app = signed_in(fake, open_page)
    assert "aren't open to the internet" in shown(app)
    assert "-L 3100:localhost:3000" in shown(app)
    assert "ubuntu@assistant.example.com" in shown(app)
    assert [link.proto.url for link in app.get("link_button")] == ["http://localhost:3100"]
