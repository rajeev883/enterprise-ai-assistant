"""Who is asking. The UI signs a short-lived token for the person who is logged in."""

import hashlib
import hmac
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

DEMO = "demo"

_bearer = HTTPBearer(auto_error=False, description="Only needed when AUTH_SECRET is set")


def key(secret: str) -> str:
    """The same as in the UI. Each purpose gets its own key from the one secret."""
    return hmac.new(secret.encode(), b"user token", hashlib.sha256).hexdigest()


def user_from(token: str, secret: str) -> str:
    """Raises jwt.InvalidTokenError unless the UI made this token in the last minute."""
    claims = jwt.decode(
        token,
        key(secret),
        algorithms=["HS256"],
        audience="agents",
        leeway=10,
        options={"require": ["sub", "aud", "exp"]},
    )
    return str(claims["sub"])


async def current_user(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> str:
    """Without a secret nobody can prove who they are, so everyone is the demo user. A
    request can never just name a user."""
    secret: str = request.app.state.auth_secret
    if not secret:
        return DEMO
    try:
        return user_from(credentials.credentials if credentials else "", secret)
    except jwt.InvalidTokenError as exc:
        raise HTTPException(
            401,
            "No valid login. The UI and the agent service need the same AUTH_SECRET.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


User = Annotated[str, Depends(current_user)]
