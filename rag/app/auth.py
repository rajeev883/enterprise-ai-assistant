"""Who is asking about their own PDFs. The UI signs a short-lived token for that person.

The shared documents need no token, because everyone may read them.
"""

import hashlib
import hmac
from dataclasses import dataclass
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

_bearer = HTTPBearer(auto_error=False, description="Only needed when AUTH_SECRET is set")


@dataclass(frozen=True)
class Person:
    id: str
    guest: bool = False


DEMO = Person("demo")


def key(secret: str) -> str:
    """The same as in the UI. Each purpose gets its own key from the one secret."""
    return hmac.new(secret.encode(), b"user token", hashlib.sha256).hexdigest()


def person_from(token: str, secret: str) -> Person:
    """Raises jwt.InvalidTokenError unless the UI made this token for this service in the
    last minute."""
    claims = jwt.decode(
        token,
        key(secret),
        algorithms=["HS256"],
        audience="documents",
        leeway=10,
        options={"require": ["sub", "aud", "exp"]},
    )
    return Person(str(claims["sub"]), guest=claims.get("guest") is True)


async def current_person(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Person:
    """Without a secret nobody can prove who they are, so everyone is the demo user."""
    secret: str = request.app.state.auth_secret
    if not secret:
        return DEMO
    try:
        return person_from(credentials.credentials if credentials else "", secret)
    except jwt.InvalidTokenError as exc:
        raise HTTPException(
            401,
            "No valid login. The UI and document search need the same AUTH_SECRET.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


CurrentPerson = Annotated[Person, Depends(current_person)]
