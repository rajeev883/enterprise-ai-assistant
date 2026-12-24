"""Who is using the UI, and what they may see.

People sign in with Google, through Streamlit's own OpenID Connect support, so there are
no passwords to keep. A site can also let guests in, who only get to ask a few questions.
Without the Google settings there is one user, "demo", and the UI
only opens on the computer it runs on.
"""

import hashlib
import hmac
import os
import secrets
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

import jwt
import streamlit as st

from app import front

GOOGLE = "https://accounts.google.com/.well-known/openid-configuration"
DEMO = "demo"
_LOCAL = ("localhost", "127.0.0.1", "::1")
_MIN_SECRET = 32
_TOKEN_SECONDS = 60
_GUEST = "guest"  # where the browser session keeps a guest's id


class NotSignedIn(Exception):
    pass


@dataclass(frozen=True)
class Settings:
    client_id: str
    client_secret: str
    secret: str
    admins: tuple[str, ...]
    allowed: tuple[str, ...]  # addresses, domains, or "*" for everyone
    public_url: str
    metadata_url: str
    guest_questions: int  # a day for each guest; 0 lets no guests in
    guest_questions_total: int  # a day for all guests together
    person_questions: int  # a day for each person who signed in; 0 is no limit

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "Settings":
        def text(name: str, default: str = "") -> str:
            return env.get(name, "").strip() or default

        def entries(name: str) -> tuple[str, ...]:
            parts = (part.strip().lower() for part in text(name).split(","))
            return tuple(part for part in parts if part)

        def number(name: str, default: int) -> int:
            value = text(name, str(default))
            return int(value) if value.isdecimal() else -1

        return cls(
            client_id=text("GOOGLE_CLIENT_ID"),
            client_secret=text("GOOGLE_CLIENT_SECRET"),
            secret=text("AUTH_SECRET"),
            admins=entries("ADMIN_EMAILS"),
            allowed=entries("ALLOWED_EMAILS"),
            public_url=text("PUBLIC_URL", "http://localhost:8501").rstrip("/"),
            metadata_url=text("OIDC_METADATA_URL", GOOGLE),
            guest_questions=number("GUEST_QUESTIONS", 0),
            guest_questions_total=number("GUEST_QUESTIONS_TOTAL", 30),
            person_questions=number("PERSON_QUESTIONS", 100),
        )

    @property
    def on(self) -> bool:
        """One Google setting is enough, so a half-finished setup is never open."""
        return bool(self.client_id or self.client_secret)

    @property
    def is_local(self) -> bool:
        """Whether people open the UI on the computer it runs on."""
        return _is_local(urlsplit(self.public_url).netloc)

    def problems(self) -> list[str]:
        found = []
        if self.on:
            if not self.client_id:
                found.append("GOOGLE_CLIENT_ID is empty.")
            if not self.client_secret:
                found.append("GOOGLE_CLIENT_SECRET is empty.")
            if not self.admins:
                found.append("ADMIN_EMAILS is empty, so nobody could open the Admin page.")
        if self.guest_questions < 0:
            found.append("GUEST_QUESTIONS has to be a whole number.")
        if self.guest_questions_total < 0:
            found.append("GUEST_QUESTIONS_TOTAL has to be a whole number.")
        if self.person_questions < 0:
            found.append("PERSON_QUESTIONS has to be a whole number.")
        if (self.on or self.secret) and len(self.secret) < _MIN_SECRET:
            found.append(f"AUTH_SECRET needs at least {_MIN_SECRET} characters.")
        return found

    def is_admin(self, email: str) -> bool:
        return email in self.admins

    def may_enter(self, email: str) -> bool:
        domain = email.rpartition("@")[2]
        return self.is_admin(email) or any(e in self.allowed for e in ("*", email, domain))


settings = Settings.from_env(os.environ)


# --- the current person ---


def _email(claims: Mapping[str, Any]) -> str:
    """The address, if the provider has checked that it is theirs."""
    if claims.get("email_verified") is not True:
        return ""
    return str(claims.get("email") or "").lower()


def _user() -> Mapping[str, Any]:
    """A separate function, so tests can put somebody here."""
    return st.user


def _signed_in() -> bool:
    return bool(_user().get("is_logged_in"))


def _has_account() -> bool:
    user = _user()
    return _signed_in() and settings.may_enter(_email(user)) and bool(user.get("sub"))


def user_id() -> str:
    """The id that a person's data is stored under. It is Google's id for the account,
    because an address can change hands. Raises NotSignedIn if they may not come in."""
    if not settings.on:
        return DEMO
    if _has_account():
        return str(_user()["sub"])
    if is_guest():
        return str(st.session_state[_GUEST])
    raise NotSignedIn


def is_guest() -> bool:
    return (
        settings.on
        and settings.guest_questions > 0
        and _GUEST in st.session_state
        and not _has_account()
    )


def _enter_as_guest() -> None:
    # Random, and new for each visit. An id made from the network address would be the
    # same for everyone in an office.
    st.session_state[_GUEST] = f"guest-{secrets.token_urlsafe(16)}"


def _leave_as_guest() -> None:
    st.session_state.clear()


def is_admin() -> bool:
    return not settings.on or (_signed_in() and settings.is_admin(_email(_user())))


# --- what the other services see ---


def derive(secret: str, purpose: str) -> str:
    """A key for each purpose, so one setting is enough and no key works for another job."""
    return hmac.new(secret.encode(), purpose.encode(), hashlib.sha256).hexdigest()


def token(user: str, audience: str = "agents", guest: bool = False) -> str:
    """Tells one service who is asking, for a minute. It can't be made up without the
    secret that the services share."""
    now = int(time.time())
    claims: dict[str, Any] = {
        "sub": user,
        "aud": audience,
        "iat": now,
        "exp": now + _TOKEN_SECONDS,
    }
    if guest:
        claims["guest"] = True
    return jwt.encode(claims, derive(settings.secret, "user token"), algorithm="HS256")


def headers(audience: str = "agents") -> dict[str, str]:
    user, guest = user_id(), is_guest()
    if guest and audience == "agents":
        raise NotSignedIn  # a task costs too many requests to be free for everyone
    if not settings.secret:
        return {}
    return {"Authorization": f"Bearer {token(user, audience, guest)}"}


# --- the door ---


def enter() -> bool:
    """Show what is in the way, or return True if the pages may be shown."""
    if problems := settings.problems():
        st.title("The login isn't set up yet")
        st.markdown("Correct this in the `.env` file, then start the containers again:")
        st.markdown("\n".join(f"- {problem}" for problem in problems))
        return False
    if not settings.on:
        if _is_local(st.context.headers.get("Host")):
            return True
        st.title("The login isn't set up yet")
        st.markdown(
            "Without a login, this page only opens on the computer it runs on, at "
            "`http://localhost:8501`."
        )
        return False
    if _has_account():
        with st.sidebar:
            st.caption("Signed in as")
            st.text(_email(_user()))
            st.button("Sign out", icon=":material/logout:", on_click=st.logout)
    elif is_guest():
        with st.sidebar:
            st.markdown("You are a guest")
            st.caption("With an invitation, you can also give the agents a task.")
            st.button("Leave the demo", icon=":material/logout:", on_click=_leave_as_guest)
    elif _signed_in():
        st.title("You don't have access")
        st.markdown("You are signed in as:")
        st.text(_user().get("email") or "an account without an address")
        st.markdown("Use another account, or ask the person who runs this site to add you.")
        _guest_button()
        _guest_terms()
        st.button("Sign out", icon=":material/logout:", on_click=st.logout)
        _privacy_link()
        return False
    else:
        _front_page()
        return False
    with st.sidebar:
        _privacy_link()
    return True


def _front_page() -> None:
    st.set_page_config(layout="wide")
    with st.container(key="front"):
        left, right = st.columns([11, 10], gap="large", vertical_alignment="center")
        with left:
            front.title()
            name = "Sign in with Google" if settings.metadata_url == GOOGLE else "Sign in"
            guests = settings.guest_questions > 0
            kind: Literal["primary", "secondary"] = "secondary" if guests else "primary"
            with st.container(horizontal=True):
                _guest_button()
                st.button(name, type=kind, icon=":material/login:", on_click=st.login)
            _guest_terms()
            if guests:
                st.caption("Have you been invited? Sign in to use the agents too.")
        with right:
            front.example()
        front.more()
        _privacy_link()


def _guest_button() -> None:
    if settings.guest_questions > 0:
        st.button("Try it", type="primary", icon=":material/play_arrow:", on_click=_enter_as_guest)


def _guest_terms() -> None:
    if settings.guest_questions > 0:
        count = settings.guest_questions
        questions = "1 question" if count == 1 else f"{count} questions"
        st.caption(
            f"No account needed. You can ask {questions} a day. An AI provider answers them, "
            "so don't type anything private."
        )


def _privacy_link() -> None:
    # The page comes from Caddy, which only runs on the public server.
    if not settings.is_local:
        st.markdown(f"[Privacy]({settings.public_url}/privacy)")


def _is_local(host: str | None) -> bool:
    try:
        return urlsplit(f"//{host}").hostname in _LOCAL
    except ValueError:
        return False
