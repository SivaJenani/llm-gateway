from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from ..core.auth import generate_key, hash_key, require_admin
from ..models import ApiKey, Team, UsageLog

router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])


class TeamIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    monthly_budget_usd: float | None = Field(default=None, ge=0)


class KeyIn(BaseModel):
    team_id: int
    rpm_limit: int = Field(default=60, ge=1)


@router.post("/teams", status_code=201)
async def create_team(body: TeamIn, request: Request):
    async with request.app.state.db.session_factory() as s:
        team = Team(name=body.name, monthly_budget_usd=body.monthly_budget_usd)
        s.add(team)
        try:
            await s.commit()
        except IntegrityError:
            raise HTTPException(409, "Team name already exists")
        return {"id": team.id, "name": team.name, "monthly_budget_usd": team.monthly_budget_usd}


@router.post("/keys", status_code=201)
async def create_key(body: KeyIn, request: Request):
    async with request.app.state.db.session_factory() as s:
        if await s.get(Team, body.team_id) is None:
            raise HTTPException(404, "Team not found")
        raw = generate_key()
        key = ApiKey(
            team_id=body.team_id, key_hash=hash_key(raw), prefix=raw[:8], rpm_limit=body.rpm_limit
        )
        s.add(key)
        await s.commit()
        # The raw key is shown exactly once. Only its hash is stored.
        return {"id": key.id, "api_key": raw, "prefix": key.prefix, "rpm_limit": key.rpm_limit}


@router.delete("/keys/{key_id}")
async def revoke_key(key_id: int, request: Request):
    async with request.app.state.db.session_factory() as s:
        key = await s.get(ApiKey, key_id)
        if key is None:
            raise HTTPException(404, "Key not found")
        key.is_active = False
        await s.commit()
        return {"id": key_id, "revoked": True}


@router.get("/usage")
async def usage(request: Request, team_id: int | None = None):
    async with request.app.state.db.session_factory() as s:
        q = select(
            UsageLog.provider,
            func.count(UsageLog.id),
            func.coalesce(func.sum(UsageLog.prompt_tokens + UsageLog.completion_tokens), 0),
            func.coalesce(func.sum(UsageLog.cost_usd), 0.0),
            func.coalesce(func.avg(UsageLog.latency_ms), 0.0),
            func.coalesce(func.sum(UsageLog.fallback_used), 0),
        ).group_by(UsageLog.provider)
        if team_id is not None:
            q = q.where(UsageLog.team_id == team_id)
        rows = (await s.execute(q)).all()
    return [
        {
            "provider": r[0] or "none(failed)",
            "requests": r[1],
            "tokens": int(r[2]),
            "cost_usd": round(float(r[3]), 6),
            "avg_latency_ms": round(float(r[4]), 1),
            "fallback_served": int(r[5]),
        }
        for r in rows
    ]


@router.get("/providers")
async def providers(request: Request):
    st = request.app.state
    return [
        {"provider": a.name, "circuit_open": await st.breaker.is_open(a.name)} for a in st.route
    ]
