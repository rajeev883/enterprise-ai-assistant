"""Guests: how they get in, what they may do, and that their limits hold. Counting needs a
real Redis, so those tests run when TEST_REDIS_URL is set, as CI does."""

import os

import jwt
import pytest
from conftest import press, shown
from redis import Redis
from test_login import COMPLETE, SECRET
from test_pages import ndjson
from test_uploads import own

from app import guests, login, services, uploads
from app.services import Problem

OPEN = COMPLETE | {
    "GUEST_QUESTIONS": "2",
    "GUEST_QUESTIONS_TOTAL": "5",
    "PUBLIC_URL": "https://assistant.example.com",
}
ANSWER = {"answer": "At most $300 [1].", "citations": [], "confidence": "high", "removed": []}


@pytest.fixture
def redis(monkeypatch):
    url = os.environ.get("TEST_REDIS_URL")
    if not url:
        pytest.skip("needs TEST_REDIS_URL")
    client = Redis.from_url(url)
    client.flushdb()
    monkeypatch.setattr(guests, "redis", client)
    yield client
    client.flushdb()


@pytest.fixture
def no_redis(monkeypatch):
    monkeypatch.setattr(guests, "redis", Redis(port=1, socket_connect_timeout=0.1))


@pytest.fixture
def guest(monkeypatch):
    """Ask as a guest from an address, without a page."""
    monkeypatch.setattr(login, "settings", login.Settings.from_env(OPEN))
    monkeypatch.setattr(login, "_user", lambda: {"is_logged_in": False})
    monkeypatch.setattr(login.st, "session_state", {"guest": "guest-1"})

    def from_(address):
        headers = {"X-Forwarded-For": address}
        monkeypatch.setattr(login.st.context.__class__, "headers", headers)

    from_("203.0.113.7")
    return from_


def answers(fake):
    line = services.json.dumps({"answer": ANSWER}) + "\n"
    fake.replies["POST /ask/stream"] = lambda body: services.httpx.Response(200, text=line)


# --- the door ---


def test_without_the_setting_there_is_no_guest_demo(visit):
    app, _ = visit(COMPLETE)
    assert "Try it" not in [button.label for button in app.button]


def test_a_guest_gets_only_questions(visit, fake, no_redis):
    app, pages = visit(OPEN)
    assert pages == []
    assert "https://assistant.example.com/privacy" in shown(app)
    press(app, "Try it")
    assert pages == ["Chat", "Your PDF"]
    assert not app.segmented_control
    assert "You are a guest" in shown(app)
    assert not any("/approvals" in call for call, _ in fake.requests)
    press(app, "Leave the demo")
    assert "Try it" in [button.label for button in app.button]


def test_somebody_without_an_invitation_can_still_be_a_guest(visit, no_redis):
    app, pages = visit(OPEN, "stranger@other.org")
    assert "You don't have access" in shown(app)
    press(app, "Try it")
    assert pages == ["Chat", "Your PDF"]


def test_an_old_guest_visit_ends_when_the_demo_is_turned_off(monkeypatch, guest):
    assert login.is_guest()
    monkeypatch.setattr(login, "settings", login.Settings.from_env(COMPLETE))
    assert not login.is_guest()
    with pytest.raises(login.NotSignedIn):
        login.user_id()


@pytest.mark.parametrize("name", ["GUEST_QUESTIONS", "GUEST_QUESTIONS_TOTAL"])
@pytest.mark.parametrize("value", ["five", "-1", "2.5"])
def test_a_limit_that_is_no_number_closes_the_site(visit, name, value):
    app, pages = visit(OPEN | {name: value})
    assert pages == []
    assert name in shown(app)


# --- what the services are told ---


def test_a_guest_cant_reach_the_agents(guest, fake):
    for call in (services.recent_runs, services.memory, lambda: services.start_run("Hi")):
        with pytest.raises(Problem, match="signed out"):
            call()
    assert fake.requests == []


def test_a_token_for_another_service_says_that_it_is_a_guest(guest):
    sent = login.headers("documents")["Authorization"].removeprefix("Bearer ")
    key = login.derive(SECRET, "user token")
    claims = jwt.decode(sent, key, algorithms=["HS256"], audience="documents")
    assert (claims["sub"], claims["guest"]) == ("guest-1", True)
    with pytest.raises(jwt.InvalidAudienceError):
        jwt.decode(sent, key, algorithms=["HS256"], audience="agents")


def test_only_guests_ask_for_providers_that_dont_train(guest, fake, monkeypatch):
    answers(fake)
    list(services.ask("Hotels?"))
    monkeypatch.setattr(login.st, "session_state", {})
    list(services.ask("Hotels?"))
    assert [body["private"] for body in fake.sent("POST /ask/stream")] == [True, False]


# --- the limits ---


def test_a_guest_asks_until_the_questions_are_used_up(visit, fake, redis):
    answers(fake)
    app, _ = visit(OPEN)
    press(app, "Try it")
    assert "2 guest questions left today" in shown(app)
    app.chat_input[0].set_value("Hotels?").run()
    assert "At most $300" in shown(app)
    assert "1 guest question left today" in shown(app)
    app.chat_input[0].set_value("Hotels?").run()
    app.chat_input[0].set_value("Hotels?").run()
    assert "You have used your guest questions for today" in shown(app)
    assert "in about 24 hours" in shown(app)
    assert len(fake.sent("POST /ask/stream")) == 2


def test_a_reload_gives_no_new_questions(visit, fake, redis):
    answers(fake)
    for _ in range(2):
        app, _ = visit(OPEN)
        press(app, "Try it")
        app.chat_input[0].set_value("Hotels?").run()
    app, _ = visit(OPEN)
    press(app, "Try it")
    assert "0 guest questions left today" in shown(app)


def test_each_address_has_its_own_count_and_all_share_one(guest, redis):
    for last in (1, 2):
        guest(f"203.0.113.{last}")
        guests.spend()
        guests.spend()
        with pytest.raises(Problem, match="You have used"):
            guests.spend()
    guest("203.0.113.3")
    assert guests.left() == 1
    guests.spend()
    with pytest.raises(Problem, match="All guest questions"):
        guests.spend()


def test_a_made_up_address_gives_no_new_questions(guest, redis):
    for made_up in ("1.1.1.1", "2.2.2.2"):
        guest(f"{made_up}, 203.0.113.7")
        guests.spend()
    guest("3.3.3.3, 203.0.113.7")
    assert guests.left() == 0


def test_one_ipv6_network_is_one_guest(guest, redis):
    guest("2001:db8:1:2::5")
    guests.spend()
    guest("2001:db8:1:2:ffff::9")
    assert guests.left() == 1
    guest("2001:db8:1:3::5")
    assert guests.left() == 2


def test_a_question_that_fails_is_free(visit, fake, redis):
    app, _ = visit(OPEN)
    press(app, "Try it")
    app.chat_input[0].set_value("Hotels?").run()  # document search isn't running
    assert "2 guest questions left today" in shown(app)
    assert redis.get("guests:all") == b"0"


def test_nothing_is_kept_for_longer_than_a_day_and_no_address_at_all(guest, redis):
    guests.spend()
    keys = redis.keys()
    assert len(keys) == 2
    assert all(0 < redis.ttl(key) <= 24 * 60 * 60 for key in keys)
    assert b"203.0.113.7" not in b" ".join(keys)
    redis.delete(*keys)
    guests.give_back()  # after the day is over
    assert redis.keys() == []


@pytest.fixture
def signed_in(monkeypatch, guest):
    """Ask as this account, with a limit of 2 questions."""

    def as_(sub):
        person = {"is_logged_in": True, "sub": sub, "email": "x@example.com"}
        monkeypatch.setattr(login, "_user", lambda: person | {"email_verified": True})

    env = OPEN | {"PERSON_QUESTIONS": "2"}
    monkeypatch.setattr(login, "settings", login.Settings.from_env(env))
    as_("g-1")
    return as_


def test_signed_in_people_have_a_count_of_their_own(signed_in, redis):
    guests.spend()
    guests.spend()
    with pytest.raises(Problem, match="used your questions for today"):
        guests.spend()
    signed_in("g-2")
    guests.spend()
    guests.give_back()
    assert sorted(redis.mget(redis.keys())) == [b"0", b"2"]
    assert not redis.exists("guests:all")
    assert b"g-1" not in b" ".join(redis.keys())


def test_the_limit_for_people_can_be_turned_off(signed_in, redis, monkeypatch):
    monkeypatch.setattr(
        login, "settings", login.Settings.from_env(OPEN | {"PERSON_QUESTIONS": "0"})
    )
    guests.spend()
    assert redis.keys() == []


def test_without_redis_invited_people_can_still_ask(signed_in, no_redis):
    guests.spend()
    guests.give_back()


def test_a_reload_gives_a_guest_no_new_uploads(guest, redis, monkeypatch):
    for visit in range(3):
        monkeypatch.setattr(login.st, "session_state", {"guest": f"guest-{visit}"})
        guests.upload()
    with pytest.raises(Problem, match="used your PDF uploads"):
        guests.upload()
    assert guests.left() == 2  # questions are counted apart
    guest("203.0.113.8")
    guests.upload()


def test_without_redis_guests_have_to_wait(guest, no_redis, fake):
    assert guests.left() is None
    with pytest.raises(Problem, match="isn't available"), guests.question():
        pytest.fail("the question went through")


def test_a_question_about_an_own_pdf_is_one_of_the_guests_questions(fake, guest, redis):
    fake.replies["GET /uploads"] = own("lease")
    fake.replies["POST /uploads/id-lease/ask/stream"] = ndjson({"answer": ANSWER})
    turn = {"question": "What is the rent?"}
    uploads._answer("id-lease", turn)
    assert "answer" in turn
    assert guests.left() == uploads._questions_left(own("lease")) == 1
    guests.spend()
    refused = {"question": "And the deposit?"}
    uploads._answer("id-lease", refused)
    assert "used your guest questions" in refused["problem"].title
    assert len(fake.sent("POST /uploads/id-lease/ask/stream")) == 1
