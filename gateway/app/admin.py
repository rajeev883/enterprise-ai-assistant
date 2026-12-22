"""Admin endpoints: teams, keys, budgets and usage. All need the X-Admin-Key header."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.auth import hash_key, new_api_key, require_admin
from app.budgets import MONTH_START, TeamUsage, usage_this_month
from app.db import Pool

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])

Name = Annotated[str, Field(min_length=1, max_length=100)]
Budget = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)]
Limit = Annotated[int, Field(gt=0, le=2_000_000_000)]


class TeamCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name
    monthly_budget_usd: Budget
    rpm_limit: Limit = 60
    tpm_limit: Limit = 100_000


class TeamUpdate(BaseModel):
    """Only the fields that are sent are changed."""

    model_config = ConfigDict(extra="forbid")

    monthly_budget_usd: Budget | None = None
    rpm_limit: Limit | None = None
    tpm_limit: Limit | None = None


class TeamOut(BaseModel):
    id: int
    name: str
    monthly_budget_usd: Decimal
    rpm_limit: int
    tpm_limit: int
    created_at: datetime


class KeyInfo(BaseModel):
    id: int
    created_at: datetime
    last_used_at: datetime | None = Field(description="This month (UTC), or null")


class TeamWithKeys(TeamOut):
    keys: list[KeyInfo] = Field(description="Those that still work")


class KeyOut(BaseModel):
    id: int
    team_id: int
    key: str = Field(description="Shown only once. The gateway keeps just a hash.")


def _pool(request: Request) -> Pool:
    pool: Pool = request.app.state.pool
    return pool


Database = Annotated[Pool, Depends(_pool)]

_TEAM_COLUMNS = "id, name, monthly_budget_usd, rpm_limit, tpm_limit, created_at"


@router.post("/teams", status_code=201)
async def create_team(team: TeamCreate, pool: Database) -> TeamOut:
    try:
        row = await pool.fetchrow(
            "INSERT INTO teams (name, monthly_budget_usd, rpm_limit, tpm_limit) "
            f"VALUES ($1, $2, $3, $4) RETURNING {_TEAM_COLUMNS}",
            team.name,
            team.monthly_budget_usd,
            team.rpm_limit,
            team.tpm_limit,
        )
    except asyncpg.UniqueViolationError:
        raise HTTPException(409, f"A team named '{team.name}' already exists") from None
    assert row is not None
    return TeamOut(**row)


@router.get("/teams")
async def list_teams(pool: Database) -> list[TeamWithKeys]:
    teams = await pool.fetch(f"SELECT {_TEAM_COLUMNS} FROM teams ORDER BY id")
    # Starting from the team lets the usage log's index find each key's rows.
    keys = await pool.fetch(
        f"""
        SELECT k.id, k.team_id, k.created_at, max(u.ts) AS last_used_at
        FROM api_keys k LEFT JOIN usage_logs u
          ON u.team_id = k.team_id AND u.key_id = k.id AND u.ts >= {MONTH_START}
        WHERE k.revoked_at IS NULL GROUP BY k.id ORDER BY k.id
        """
    )
    by_team: dict[int, list[KeyInfo]] = {}
    for key in keys:
        by_team.setdefault(key["team_id"], []).append(KeyInfo(**key))
    return [TeamWithKeys(**team, keys=by_team.get(team["id"], [])) for team in teams]


@router.patch("/teams/{team_id}")
async def update_team(team_id: int, change: TeamUpdate, pool: Database) -> TeamOut:
    row = await pool.fetchrow(
        "UPDATE teams SET monthly_budget_usd = coalesce($2, monthly_budget_usd), "
        "rpm_limit = coalesce($3, rpm_limit), tpm_limit = coalesce($4, tpm_limit) "
        f"WHERE id = $1 RETURNING {_TEAM_COLUMNS}",
        team_id,
        change.monthly_budget_usd,
        change.rpm_limit,
        change.tpm_limit,
    )
    if row is None:
        raise HTTPException(404, "No such team")
    return TeamOut(**row)


@router.post("/teams/{team_id}/keys", status_code=201)
async def create_key(team_id: int, pool: Database) -> KeyOut:
    key = new_api_key()
    try:
        key_id = await pool.fetchval(
            "INSERT INTO api_keys (team_id, key_hash) VALUES ($1, $2) RETURNING id",
            team_id,
            hash_key(key),
        )
    except asyncpg.ForeignKeyViolationError:
        raise HTTPException(404, "No such team") from None
    return KeyOut(id=key_id, team_id=team_id, key=key)


@router.delete("/keys/{key_id}", status_code=204)
async def revoke_key(key_id: int, pool: Database) -> None:
    """Takes effect on the next request. The row stays, so old usage can be traced."""
    found = await pool.fetchval(
        "UPDATE api_keys SET revoked_at = coalesce(revoked_at, now()) WHERE id = $1 RETURNING id",
        key_id,
    )
    if found is None:
        raise HTTPException(404, "No such key")


@router.get("/usage")
async def usage(pool: Database) -> list[TeamUsage]:
    """Each team's spend and traffic since the start of the month (UTC)."""
    return await usage_this_month(pool)
