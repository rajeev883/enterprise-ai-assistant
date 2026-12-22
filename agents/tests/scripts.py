"""Replies for whole runs, in the order the graph asks for them."""

from conftest import calls, says

REQUEST = "Tell dana@example.com what the hotel limit is. I like short emails."
EMAIL = {"subject": "Hotel limit", "body": "Hi Dana,\nthe limit is $300 a night [1]."}
SENT_BODY = "Hi Dana,\nthe limit is $300 a night."

RESEARCH = [
    calls(("research", {"questions": ["What is the hotel limit?"]})),
    calls(("rag_search", {"question": "What is the hotel limit?"})),
    says("$300 a night [1]."),
]
WRITE = calls(("write", {"instructions": "Tell Dana the hotel limit"}))
DRAFT = calls(("draft_email", EMAIL))
APPROVED = calls(("submit_review", {"approved": True}))
REFUSED = calls(("submit_review", {"approved": False, "problems": ["Too long"]}))
SEND = [
    calls(("act", {"instructions": "Send the draft to dana@example.com"})),
    calls(("send_email", {"to": "dana@example.com"})),
]
FINISH = calls(("finish", {"answer": "I told Dana that the limit is $300 [1]."}))
PREFERENCE = calls(("save_preference", {"key": "reply_length", "value": "short"}))

UNTIL_APPROVAL = [*RESEARCH, WRITE, DRAFT, APPROVED, *SEND]
AFTER_APPROVAL = [FINISH, PREFERENCE]
