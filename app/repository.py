from datetime import datetime, timezone

from sqlalchemy import Integer, cast, func, select

from .models import ApiKey, Team, UsageLog


class Repository:
    def __init__(self, sessions):
        self.sessions = sessions

    async def create_team(self, name: str, budget: float | None) -> Team:
        async with self.sessions.begin() as s:
            team = Team(name=name, monthly_budget_usd=budget)
            s.add(team)
            await s.flush()
        return team

    async def issue_key(self, team_id, key_hash, prefix, rpm_limit):
        async with self.sessions.begin() as s:
            if await s.get(Team, team_id) is None:
                return None
            key = ApiKey(team_id=team_id, key_hash=key_hash, prefix=prefix, rpm_limit=rpm_limit)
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
                select(ApiKey).where(ApiKey.key_hash == digest, ApiKey.is_active.is_(True))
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

    async def log_usage(self, **fields):
        async with self.sessions.begin() as s:
            s.add(UsageLog(**fields))

    async def usage(self, team_id=None, start=None, end=None):
        q = select(
            UsageLog.provider,
            func.count(UsageLog.id),
            func.sum(UsageLog.prompt_tokens + UsageLog.completion_tokens),
            func.sum(UsageLog.cost_usd),
            func.avg(UsageLog.latency_ms),
            func.sum(cast(UsageLog.fallback_used, Integer)),
        ).group_by(UsageLog.provider)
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
