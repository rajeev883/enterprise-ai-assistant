"""Who gets in, who sees the Admin page, and what the agent service is told."""

import tomllib
from pathlib import Path

import jwt
import pytest
from conftest import shown
from streamlit.testing.v1 import AppTest

from app import login, services, start
from app.login import Settings

SECRET = "a-long-random-value-only-for-tests"
COMPLETE = {
    "GOOGLE_CLIENT_ID": "id",
    "GOOGLE_CLIENT_SECRET": 'quote" and \\',
    "AUTH_SECRET": SECRET,
    "ADMIN_EMAILS": "Boss@example.com",
    "ALLOWED_EMAILS": "ann@other.org, example.com",
}
MAIN = str(Path(__file__).parent.parent / "main.py")


@pytest.fixture
def visit(monkeypatch, fake):
    """Open the site with these settings, as this person."""

    def visit_(env, email=None, host="assistant.example.com", **claims):
        user = {"is_logged_in": False}
        if email:
            user = {"is_logged_in": True, "sub": "g-1", "email": email, "email_verified": True}
        monkeypatch.setattr(login, "settings", Settings.from_env(env))
        monkeypatch.setattr(login, "_user", lambda: user | claims)
        monkeypatch.setattr(login.st.context.__class__, "headers", {"Host": host})
        # AppTest can't list the pages of st.navigation, so note what it is given.
        pages = []
        real = login.st.navigation

        def navigation(given):
            pages.extend(page.title for page in given)
            return real(given)

        monkeypatch.setattr(login.st, "navigation", navigation)
        app = AppTest.from_file(MAIN, default_timeout=20).run()
        assert not app.exception
        return app, pages

    return visit_


# --- without a login ---


@pytest.mark.parametrize("host", ["localhost:8501", "127.0.0.1:8501", "[::1]:8501"])
def test_without_settings_it_works_on_this_computer(visit, host):
    _, pages = visit({}, host=host)
    assert pages == ["Chat", "Your PDF", "Tasks", "Memory", "Admin"]


@pytest.mark.parametrize("host", ["assistant.example.com", "localhost.example.com", "", "["])
def test_without_settings_it_opens_nowhere_else(visit, host):
    app, pages = visit({}, host=host)
    assert pages == []
    assert "only opens on the computer it runs on" in shown(app)


@pytest.mark.parametrize("missing", [name for name in COMPLETE if name != "ALLOWED_EMAILS"])
def test_a_half_finished_setup_is_closed_and_says_what_is_missing(visit, missing):
    app, pages = visit(COMPLETE | {missing: ""}, host="localhost:8501")
    assert pages == []
    assert missing in shown(app)


# --- with a login ---


def test_a_visitor_sees_only_the_sign_in_button(visit, fake):
    app, pages = visit(COMPLETE)
    assert pages == []
    assert [button.label for button in app.button] == ["Sign in with Google"]
    assert fake.requests == []


@pytest.mark.parametrize("email", ["ann@other.org", "new@example.com", "ANN@other.org"])
def test_a_user_gets_every_page_but_admin(visit, email):
    app, pages = visit(COMPLETE, email)
    assert pages == ["Chat", "Your PDF", "Tasks", "Memory"]
    assert email.lower() in shown(app)


def test_an_admin_gets_the_admin_page(visit):
    _, pages = visit(COMPLETE, "boss@example.com")
    assert pages[-1] == "Admin"


@pytest.mark.parametrize("email", ["bob@other.org", "x@sub.example.com", "x@notexample.com"])
def test_others_are_turned_away(visit, email):
    app, pages = visit(COMPLETE, email)
    assert pages == []
    assert "You don't have access" in shown(app)
    assert [button.label for button in app.button] == ["Sign out"]


@pytest.mark.parametrize("verified", [False, None, "false"])
def test_an_unchecked_address_is_worth_nothing(visit, verified):
    _, pages = visit(COMPLETE, "boss@example.com", email_verified=verified)
    assert pages == []


def test_who_may_sign_in():
    only_admins = Settings.from_env(COMPLETE | {"ALLOWED_EMAILS": ""})
    assert only_admins.may_enter("boss@example.com")
    assert not only_admins.may_enter("ann@other.org")
    everyone = Settings.from_env(COMPLETE | {"ALLOWED_EMAILS": "*"})
    assert everyone.may_enter("x@anywhere.net")
    assert not everyone.is_admin("x@anywhere.net")


# --- what the services are told ---


def person(monkeypatch, env, **user):
    monkeypatch.setattr(login, "settings", Settings.from_env(env))
    monkeypatch.setattr(login, "_user", lambda: user)


def test_a_token_names_the_user_and_the_one_service_it_is_for(monkeypatch, fake):
    seen = {}
    real = fake.handle

    def handle(request):
        seen[request.url.path] = request.headers.get("authorization")
        return real(request)

    transport = services.httpx.MockTransport(handle)
    monkeypatch.setattr(services, "client", services.httpx.Client(transport=transport))
    person(
        monkeypatch,
        COMPLETE,
        is_logged_in=True,
        sub="g-7",
        email="ann@other.org",
        email_verified=True,
    )
    services.approvals()
    services.passage_count()
    fake.replies["GET /uploads"] = {}
    services.uploads()
    assert seen["/health"] is None
    key = login.derive(SECRET, "user token")
    for path, audience in (("/approvals", "agents"), ("/uploads", "documents")):
        token = seen[path].removeprefix("Bearer ")
        claims = jwt.decode(token, key, algorithms=["HS256"], audience=audience)
        assert claims["sub"] == "g-7"
        assert claims["exp"] - claims["iat"] == 60


def test_nothing_is_asked_for_somebody_who_is_not_signed_in(monkeypatch, fake):
    person(monkeypatch, COMPLETE, is_logged_in=False)
    with pytest.raises(services.Problem, match="signed out"):
        services.recent_runs()
    assert fake.requests == []


def test_commands_are_only_for_the_admin(monkeypatch, fake, open_page):
    person(
        monkeypatch,
        COMPLETE,
        is_logged_in=True,
        sub="g-7",
        email="ann@other.org",
        email_verified=True,
    )
    text = shown(open_page("tasks"))  # the agent service isn't running
    assert "tell the person who runs this site" in text
    assert "docker" not in text and "refused" not in text


# --- the file that Streamlit reads ---


def test_streamlit_gets_its_settings_in_a_private_file():
    line = start.command(Settings.from_env(COMPLETE), ["--server.port", "8501"])
    path = Path(line[-1])
    auth = tomllib.loads(path.read_text())["auth"]
    assert path.stat().st_mode & 0o077 == 0
    path.unlink()
    assert auth["client_secret"] == COMPLETE["GOOGLE_CLIENT_SECRET"]
    assert auth["redirect_uri"] == "http://localhost:8501/oauth2callback"
    assert SECRET not in auth.values()


@pytest.mark.parametrize("env", [{}, COMPLETE | {"AUTH_SECRET": "short"}])
def test_without_a_complete_login_there_is_no_file(env):
    assert "--secrets.files" not in start.command(Settings.from_env(env), [])
