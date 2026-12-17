from datetime import datetime, timezone

from sqlalchemy import Integer, cast, func, or_, select, update

from .models import ApiKey, Team, UsageLog


class BudgetExceeded(Exception):
    pass


class Repository:
    def __init__(self, sessions):
        self.sessions = sessions

    async def create_team(self, name: str, budget: float | None) -> Team:
        async with self.sessions.begin() as s:
            team = Team(name=name, monthly_budget_usd=budget)
            s.add(team)
            await s.flush()
        return team

    async def issue_key(
        self, team_id, key_hash, prefix, rpm_limit, expires_at=None, tpm_limit=100000
    ):
        async with self.sessions.begin() as s:
            if await s.get(Team, team_id) is None:
                return None
            key = ApiKey(
                team_id=team_id,
                key_hash=key_hash,
                prefix=prefix,
                rpm_limit=rpm_limit,
                expires_at=expires_at,
                tpm_limit=tpm_limit,
            )
            s.add(key)
        return key

    async def revoke_key(self, key_id):
        async with self.sessions.begin() as s:
            key = await s.get(ApiKey, key_id)
            if key is None:
                return False
            key.is_active = False
        return True

    async def active_key(self, digest):
        async with self.sessions() as s:
            return await s.scalar(
                select(ApiKey).where(
                    ApiKey.key_hash == digest,
                    ApiKey.is_active.is_(True),
                    or_(
                        ApiKey.expires_at.is_(None), ApiKey.expires_at > datetime.now(timezone.utc)
                    ),
                )
            )

    async def budget_exhausted(self, team_id):
        start = datetime.now(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        async with self.sessions() as s:
            budget = await s.scalar(select(Team.monthly_budget_usd).where(Team.id == team_id))
            if budget is None:
                return False
            spend = await s.scalar(
                select(func.coalesce(func.sum(UsageLog.cost_usd), 0)).where(
                    UsageLog.team_id == team_id, UsageLog.created_at >= start
                )
            )
            return spend >= budget

    async def reserve_budget(self, team_id, key_id, estimate):
        async with self.sessions.begin() as session:
            budget = (
                await session.execute(
                    select(Team.monthly_budget_usd).where(Team.id == team_id).with_for_update()
                )
            ).scalar_one()
            if budget is None:
                return None
            now = datetime.now(timezone.utc)
            start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            spent = await session.scalar(
                select(func.coalesce(func.sum(UsageLog.cost_usd), 0)).where(
                    UsageLog.team_id == team_id, UsageLog.created_at >= start
                )
            )
            if spent >= budget or spent + estimate > budget:
                raise BudgetExceeded
            reservation = UsageLog(
                team_id=team_id,
                api_key_id=key_id,
                status="pending",
                cost_usd=estimate,
                created_at=now,
            )
            session.add(reservation)
            await session.flush()
            return reservation.id

    async def log_usage(self, reservation_id=None, **fields):
        async with self.sessions.begin() as s:
            if reservation_id is None:
                s.add(UsageLog(**fields))
            else:
                await s.execute(
                    update(UsageLog)
                    .where(UsageLog.id == reservation_id)
                    .values({"cost_usd": 0.0, **fields})
                )

    async def usage(self, team_id=None, start=None, end=None):
        q = (
            select(
                UsageLog.provider,
                func.count(UsageLog.id),
                func.sum(UsageLog.prompt_tokens + UsageLog.completion_tokens),
                func.sum(UsageLog.cost_usd),
                func.avg(UsageLog.latency_ms),
                func.sum(cast(UsageLog.fallback_used, Integer)),
            )
            .where(UsageLog.status != "pending")
            .group_by(UsageLog.provider)
        )
        if team_id is not None:
            q = q.where(UsageLog.team_id == team_id)
        if start is not None:
            q = q.where(UsageLog.created_at >= start)
        if end is not None:
            q = q.where(UsageLog.created_at < end)
        async with self.sessions() as s:
            return [
                {
                    "provider": provider or "none(failed)",
                    "requests": count,
                    "tokens": int(tokens),
                    "cost_usd": round(float(cost), 6),
                    "avg_latency_ms": round(float(latency), 1),
                    "fallback_served": int(fallback),
                }
                for provider, count, tokens, cost, latency, fallback in (await s.execute(q)).all()
            ]
