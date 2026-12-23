"""The page for one's own PDF, against a faked document search."""

import httpx
from conftest import press, shown
from test_pages import ANSWER, ndjson

PDF = ("Lease ü.pdf", b"%PDF-1.4", "application/pdf")


def own(*names, **values):
    files = [
        {"id": f"id-{name}", "name": f"{name}.pdf", "pages": 2}
        | {"passages": 3, "expires_at": "2026-12-24T10:00:00Z"}
        for name in names
    ]
    limits = {"max_files": 3, "max_megabytes": 5, "max_pages": 50, "hours": 24}
    return {"files": files, "uploads_left": 5, "questions_left": 10} | limits | values


def test_a_pdf_is_uploaded_once_and_asked_about(fake, open_page):
    fake.replies["GET /uploads"] = own()

    def add(body):
        fake.replies["GET /uploads"] = own("lease")
        return own("lease")["files"][0]

    fake.replies["POST /uploads"] = add
    app = open_page("uploads")
    assert "deleted after 24 hours" in shown(app)
    assert not app.chat_input  # there is nothing to ask about yet
    app.file_uploader[0].set_value(PDF).run()
    assert "lease.pdf" in shown(app)
    fake.replies["POST /uploads/id-lease/ask/stream"] = ndjson({"draft": "At"}, {"answer": ANSWER})
    app.chat_input[0].set_value("Hotel limit?").run()
    assert not app.exception
    text = shown(app)
    assert "Hotel limit?" in text and "At most $300 [1]." in text and "Draft." not in text
    assert fake.sent("POST /uploads") == [b"%PDF-1.4"]
    assert fake.file_names == ["Lease%20%C3%BC.pdf"]


def test_a_refused_file_says_why_and_is_not_sent_again(fake, open_page):
    fake.replies["GET /uploads"] = own()
    detail = {"detail": "This PDF is protected with a password."}
    fake.replies["POST /uploads"] = httpx.Response(400, json=detail)
    app = open_page("uploads")
    app.file_uploader[0].set_value(PDF).run()
    app.run()
    assert "protected with a password" in shown(app)
    assert len(fake.sent("POST /uploads")) == 1


def test_each_pdf_has_its_own_chat(fake, open_page):
    fake.replies["GET /uploads"] = own("a", "b")
    fake.replies["POST /uploads/id-a/ask/stream"] = ndjson({"answer": ANSWER})
    app = open_page("uploads")
    app.chat_input[0].set_value("Hotel limit?").run()
    app.selectbox[0].set_value("id-b").run()
    assert "Hotel limit?" not in shown(app)
    app.selectbox[0].set_value("id-a").run()
    assert "Hotel limit?" in shown(app)


def test_delete_removes_the_pdf_and_its_chat(fake, open_page):
    fake.replies["GET /uploads"] = own("a")
    fake.replies["POST /uploads/id-a/ask/stream"] = ndjson({"answer": ANSWER})

    def delete(_):
        fake.replies["GET /uploads"] = own()
        return httpx.Response(204)

    fake.replies["DELETE /uploads/id-a"] = delete
    app = open_page("uploads")
    app.chat_input[0].set_value("Hotel limit?").run()
    press(app, "Delete")
    assert "a.pdf" not in shown(app) and "Hotel limit?" not in shown(app)
    assert app.session_state["pdf_chats"] == {}


def test_the_daily_limit_is_not_mistaken_for_the_models_limit(fake, open_page):
    fake.replies["GET /uploads"] = own("a")
    detail = "The daily limit for PDFs is reached: 10 questions per person."
    fake.replies["POST /uploads/id-a/ask/stream"] = httpx.Response(429, json={"detail": detail})
    app = open_page("uploads")
    app.chat_input[0].set_value("Hotel limit?").run()
    assert "10 questions per person" in shown(app)
    assert "AI model's limit" not in shown(app)


def test_nothing_can_be_sent_when_the_day_is_used_up(fake, open_page):
    fake.replies["GET /uploads"] = own("a", uploads_left=0, questions_left=0)
    app = open_page("uploads")
    assert app.chat_input[0].disabled and app.file_uploader[0].disabled


def test_with_the_most_files_there_is_no_upload_box(fake, open_page):
    fake.replies["GET /uploads"] = own("a", "b", "c")
    assert not open_page("uploads").file_uploader


def test_a_rating_never_carries_text_about_ones_own_pdf(fake, open_page):
    fake.replies["GET /uploads"] = own("a")
    answer = ANSWER | {"id": "answer-1", "private": True}
    fake.replies["POST /uploads/id-a/ask/stream"] = ndjson({"answer": answer})
    fake.replies["PUT /ratings/answer-1"] = {}
    app = open_page("uploads")
    app.chat_input[0].set_value("Hotel limit?").run()
    app.feedback[0].set_value(1).run()
    assert not app.exception
    assert fake.sent("PUT /ratings/answer-1") == [
        {"helpful": True, "question": None, "answer": None}
    ]
