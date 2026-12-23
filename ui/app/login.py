"""Who is using the UI, and what they may see.

People sign in with Google, through Streamlit's own OpenID Connect support, so there are
no passwords to keep. Without the Google settings there is one user, "demo", and the UI
only opens on the computer it runs on.
"""

import hashlib
import hmac
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import jwt
import streamlit as st

GOOGLE = "https://accounts.google.com/.well-known/openid-configuration"
DEMO = "demo"
_LOCAL = ("localhost", "127.0.0.1", "::1")
_MIN_SECRET = 32
_TOKEN_SECONDS = 60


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

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "Settings":
        def text(name: str, default: str = "") -> str:
            return env.get(name, "").strip() or default

        def entries(name: str) -> tuple[str, ...]:
            parts = (part.strip().lower() for part in text(name).split(","))
            return tuple(part for part in parts if part)

        return cls(
            client_id=text("GOOGLE_CLIENT_ID"),
            client_secret=text("GOOGLE_CLIENT_SECRET"),
            secret=text("AUTH_SECRET"),
            admins=entries("ADMIN_EMAILS"),
            allowed=entries("ALLOWED_EMAILS"),
            public_url=text("PUBLIC_URL", "http://localhost:8501").rstrip("/"),
            metadata_url=text("OIDC_METADATA_URL", GOOGLE),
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


def user_id() -> str:
    """The id that runs and memory are stored under. It is Google's id for the account,
    because an address can change hands. Raises NotSignedIn if they may not come in."""
    if not settings.on:
        return DEMO
    user = _user()
    if not _signed_in() or not settings.may_enter(_email(user)) or not user.get("sub"):
        raise NotSignedIn
    return str(user["sub"])


def is_admin() -> bool:
    return not settings.on or (_signed_in() and settings.is_admin(_email(_user())))


# --- what the other services see ---


def derive(secret: str, purpose: str) -> str:
    """A key for each purpose, so one setting is enough and no key works for another job."""
    return hmac.new(secret.encode(), purpose.encode(), hashlib.sha256).hexdigest()


def token(user: str, audience: str = "agents") -> str:
    """Tells one service who is asking, for a minute. It can't be made up without
    the secret that the services share."""
    now = int(time.time())
    claims = {"sub": user, "aud": audience, "iat": now, "exp": now + _TOKEN_SECONDS}
    return jwt.encode(claims, derive(settings.secret, "user token"), algorithm="HS256")


def headers(audience: str = "agents") -> dict[str, str]:
    user = user_id()
    return {"Authorization": f"Bearer {token(user, audience)}"} if settings.secret else {}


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
    if not _signed_in():
        st.title("Company assistant")
        st.markdown("Ask about company documents, or give the agents a task.")
        name = "Sign in with Google" if settings.metadata_url == GOOGLE else "Sign in"
        st.button(name, type="primary", icon=":material/login:", on_click=st.login)
        return False
    try:
        user_id()
    except NotSignedIn:
        st.title("You don't have access")
        st.markdown("You are signed in as:")
        st.text(_user().get("email") or "an account without an address")
        st.markdown("Use another account, or ask the person who runs this site to add you.")
        st.button("Sign out", icon=":material/logout:", on_click=st.logout)
        return False
    with st.sidebar:
        st.caption("Signed in as")
        st.text(_email(_user()))
        st.button("Sign out", icon=":material/logout:", on_click=st.logout)
    return True


def _is_local(host: str | None) -> bool:
    try:
        return urlsplit(f"//{host}").hostname in _LOCAL
    except ValueError:
        return False
