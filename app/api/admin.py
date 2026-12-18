from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy.exc import IntegrityError

from ..core.auth import generate_key, hash_key, require_admin

router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])


class TeamIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    monthly_budget_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class KeyIn(BaseModel):
    team_id: int
    rpm_limit: int = Field(default=60, ge=1, le=2147483647)
    tpm_limit: int = Field(default=100000, ge=1, le=2147483647)
    expires_at: AwareDatetime = Field(
        default_factory=lambda: datetime.now(timezone.utc) + timedelta(days=90)
    )


@router.post("/teams", status_code=201)
async def create_team(body: TeamIn, request: Request):
    try:
        team = await request.app.state.repo.create_team(body.name, body.monthly_budget_usd)
    except IntegrityError:
        raise HTTPException(409, "Team name already exists")
    return {"id": team.id, "name": team.name, "monthly_budget_usd": team.monthly_budget_usd}


@router.post("/keys", status_code=201)
async def create_key(body: KeyIn, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    raw = generate_key()
    key = await request.app.state.repo.issue_key(
        body.team_id,
        hash_key(raw),
        raw[:8],
        body.rpm_limit,
        body.expires_at.astimezone(timezone.utc),
        body.tpm_limit,
    )
    if key is None:
        raise HTTPException(404, "Team not found")
    return {
        "id": key.id,
        "api_key": raw,
        "prefix": key.prefix,
        "rpm_limit": key.rpm_limit,
        "tpm_limit": key.tpm_limit,
        "expires_at": key.expires_at,
    }


@router.delete("/keys/{key_id}")
async def revoke_key(key_id: int, request: Request):
    if not await request.app.state.repo.revoke_key(key_id):
        raise HTTPException(404, "Key not found")
    return {"id": key_id, "revoked": True}


@router.get("/usage")
async def usage(
    request: Request,
    team_id: int | None = None,
    start: AwareDatetime | None = None,
    end: AwareDatetime | None = None,
):
    if start and end and start >= end:
        raise HTTPException(422, "start must be earlier than end")
    return await request.app.state.repo.usage(team_id, start, end)


@router.get("/providers")
async def providers(request: Request):
    st = request.app.state
    return [
        {"provider": a.name, "circuit_open": await st.breaker.is_open(a.name)} for a in st.route
    ]


class RouteEntry(BaseModel):
    provider: str
    weight: int = Field(default=1, ge=1, le=10000)


class RoutePolicy(BaseModel):
    strategy: Literal["priority", "cost", "latency", "weighted"] = "priority"
    providers: list[RouteEntry] = Field(max_length=32)


@router.put("/teams/{team_id}/routing-policy")
async def replace_policy(team_id: int, body: RoutePolicy, request: Request):
    active = {adapter.name: getattr(adapter, "model", "") for adapter in request.app.state.route}
    names = [entry.provider for entry in body.providers]
    if len(set(names)) != len(names) or any(name not in active for name in names):
        raise HTTPException(422, "Choose distinct configured providers")
    entries = [(entry.provider, active[entry.provider], entry.weight) for entry in body.providers]
    if not await request.app.state.repo.replace_policy(team_id, body.strategy, entries):
        raise HTTPException(404, "Team not found")
    return body
