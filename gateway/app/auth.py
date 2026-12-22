"""Team API keys and the admin key."""

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from app.db import Pool


class InvalidApiKey(Exception):
    pass


class InvalidAdminKey(Exception):
    pass


class AdminDisabled(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Caller:
    """The team behind a request, and which of its keys was used."""

    team_id: int
    team_name: str
    key_id: int
    monthly_budget_usd: Decimal
    rpm_limit: int
    tpm_limit: int


def new_api_key() -> str:
    return "gw_" + secrets.token_urlsafe(32)


def hash_key(key: str) -> bytes:
    """SHA-256 is enough here. Slow hashes such as bcrypt protect passwords people
    choose; a random 256-bit key can't be guessed however fast the hash is."""
    return hashlib.sha256(key.encode()).digest()


# auto_error=False: we raise our own errors, in OpenAI's format.
_bearer = HTTPBearer(auto_error=False, description="A team's API key (gw_...)")
_admin_header = APIKeyHeader(
    name="X-Admin-Key", auto_error=False, description="ADMIN_API_KEY from .env"
)


async def require_team(
    request: Request, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]
) -> Caller:
    if credentials is None:
        raise InvalidApiKey
    pool: Pool = request.app.state.pool
    row = await pool.fetchrow(
        """
        SELECT k.id AS key_id, t.id AS team_id, t.name AS team_name,
               t.monthly_budget_usd, t.rpm_limit, t.tpm_limit
        FROM api_keys k JOIN teams t ON t.id = k.team_id
        WHERE k.key_hash = $1 AND k.revoked_at IS NULL
        """,
        hash_key(credentials.credentials),
    )
    if row is None:
        raise InvalidApiKey
    return Caller(**row)


async def require_admin(
    request: Request, key: Annotated[str | None, Depends(_admin_header)]
) -> None:
    expected: str | None = request.app.state.admin_key
    if not expected:
        raise AdminDisabled
    # compare_digest takes the same time wherever the first difference is.
    if key is None or not hmac.compare_digest(key.encode(), expected.encode()):
        raise InvalidAdminKey


Team = Annotated[Caller, Depends(require_team)]
