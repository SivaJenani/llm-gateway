from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import Integer, cast, delete, func, insert, literal, or_, select, update

from .models import Account, ApiKey, Model, Provider, RoutingPolicy, Team, UsageLog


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

    async def revoke_key(self, key_id, team_id=None):
        async with self.sessions.begin() as s:
            key = await s.get(ApiKey, key_id)
            if key is None or (team_id is not None and key.team_id != team_id):
                return False
            key.is_active = False
        return True

    async def register(self, username, password_hash, budget):
        async with self.sessions.begin() as session:
            team = Team(name="personal-" + uuid4().hex, monthly_budget_usd=budget)
            session.add(team)
            await session.flush()
            session.add(Account(team_id=team.id, username=username, password_hash=password_hash))
            return team.id

    async def account(self, username):
        async with self.sessions() as session:
            return await session.scalar(select(Account).where(Account.username == username))

    async def change_expiry(self, team_id, key_id, expires_at):
        async with self.sessions.begin() as session:
            return await session.scalar(
                update(ApiKey)
                .where(
                    ApiKey.team_id == team_id,
                    ApiKey.id == key_id,
                    ApiKey.is_active.is_(True),
                    or_(
                        ApiKey.expires_at.is_(None), ApiKey.expires_at > datetime.now(timezone.utc)
                    ),
                )
                .values(expires_at=expires_at)
                .returning(ApiKey.id)
            )

    async def dashboard(self, team_id):
        now = datetime.now(timezone.utc)
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        settled = UsageLog.status != "pending"
        async with self.sessions() as session:
            username, budget = (
                await session.execute(
                    select(Account.username, Team.monthly_budget_usd)
                    .join(Team)
                    .where(Account.team_id == team_id)
                )
            ).one()
            requests, tokens, spent, reserved = (
                await session.execute(
                    select(
                        func.count().filter(settled),
                        func.sum(UsageLog.prompt_tokens + UsageLog.completion_tokens).filter(
                            settled
                        ),
                        func.sum(UsageLog.cost_usd).filter(settled),
                        func.sum(UsageLog.cost_usd).filter(~settled),
                    ).where(UsageLog.team_id == team_id, UsageLog.created_at >= start)
                )
            ).one()
            keys = (
                (
                    await session.execute(
                        select(
                            ApiKey.id,
                            ApiKey.prefix,
                            ApiKey.created_at,
                            ApiKey.expires_at,
                            ApiKey.is_active,
                        )
                        .where(ApiKey.team_id == team_id)
                        .order_by(ApiKey.id.desc())
                    )
                )
                .mappings()
                .all()
            )
        return {
            "username": username,
            "requests": requests,
            "tokens": tokens or 0,
            "spent": spent or 0,
            "budget": budget,
            "reserved": reserved or 0,
            "keys": keys,
        }

    @staticmethod
    def _active_key_query(digest):
        return select(ApiKey).where(
            ApiKey.key_hash == digest,
            ApiKey.is_active.is_(True),
            or_(ApiKey.expires_at.is_(None), ApiKey.expires_at > datetime.now(timezone.utc)),
        )

    async def active_key(self, digest):
        async with self.sessions() as s:
            return await s.scalar(self._active_key_query(digest))

    async def key_with_policy(self, digest):
        """Read current credentials and the ordered team policy in one snapshot."""
        policy = (
            self._policy_query()
            .add_columns(RoutingPolicy.team_id, RoutingPolicy.priority)
            .subquery()
        )
        query = (
            self._active_key_query(digest)
            .with_only_columns(ApiKey.id, ApiKey.team_id, ApiKey.rpm_limit, ApiKey.tpm_limit)
            .add_columns(policy.c.provider, policy.c.model, policy.c.strategy, policy.c.weight)
            .outerjoin(policy, policy.c.team_id == ApiKey.team_id)
            .order_by(policy.c.priority)
        )
        async with self.sessions() as s:
            rows = (await s.execute(query)).all()
        if not rows:
            return None
        key = rows[0]
        return {
            "key_id": key.id,
            "team_id": key.team_id,
            "rpm_limit": key.rpm_limit,
            "tpm_limit": key.tpm_limit,
            "policy": rows if key.provider is not None else [],
        }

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

    async def budget_ratios(self):
        start = datetime.now(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        async with self.sessions() as session:
            rows = await session.execute(
                select(Team.id, func.sum(UsageLog.cost_usd) / Team.monthly_budget_usd)
                .join(UsageLog, UsageLog.team_id == Team.id)
                .where(Team.monthly_budget_usd > 0, UsageLog.created_at >= start)
                .group_by(Team.id, Team.monthly_budget_usd)
            )
            return rows.all()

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
            # Read spend after acquiring the team lock so prior reservations are visible.
            cost = func.coalesce(func.sum(UsageLog.cost_usd), 0)
            monthly = (
                select(cost.label("spent"))
                .where(UsageLog.team_id == team_id, UsageLog.created_at >= start)
                .subquery()
            )
            eligible = select(
                literal(team_id),
                literal(key_id),
                literal("pending"),
                literal(estimate),
                literal(now),
            ).where(monthly.c.spent < budget, monthly.c.spent + estimate <= budget)
            reservation = await session.scalar(
                insert(UsageLog.metadata.tables[UsageLog.__tablename__])
                .from_select(
                    ["team_id", "api_key_id", "status", "cost_usd", "created_at"],
                    eligible,
                )
                .returning(UsageLog.id)
            )
            if reservation is None:
                raise BudgetExceeded
            return reservation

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

    @staticmethod
    def _policy_query():
        return (
            select(
                Provider.name.label("provider"),
                Model.name.label("model"),
                RoutingPolicy.strategy,
                RoutingPolicy.weight,
            )
            .select_from(RoutingPolicy)
            .join(Model)
            .join(Provider)
        )

    async def routing_policy(self, team_id):
        query = (
            self._policy_query()
            .where(RoutingPolicy.team_id == team_id)
            .order_by(RoutingPolicy.priority)
        )
        async with self.sessions() as s:
            return (await s.execute(query)).all()

    async def recent_latencies(self, team_id):
        async with self.sessions() as s:
            sample = (
                select(UsageLog.provider, UsageLog.model, UsageLog.latency_ms)
                .where(UsageLog.team_id == team_id, UsageLog.status == "ok")
                .order_by(UsageLog.created_at.desc())
                .limit(200)
                .subquery()
            )
            rows = await s.execute(
                select(sample.c.provider, sample.c.model, func.avg(sample.c.latency_ms)).group_by(
                    sample.c.provider, sample.c.model
                )
            )
            return {(provider, model): float(ms) for provider, model, ms in rows}

    async def replace_policy(self, team_id, strategy, entries):
        from sqlalchemy.dialects.postgresql import insert

        async with self.sessions.begin() as s:
            if await s.scalar(select(Team.id).where(Team.id == team_id).with_for_update()) is None:
                return False
            await s.execute(delete(RoutingPolicy).where(RoutingPolicy.team_id == team_id))
            for priority, (provider, model, weight) in enumerate(entries):
                await s.execute(insert(Provider).values(name=provider).on_conflict_do_nothing())
                pid = await s.scalar(select(Provider.id).where(Provider.name == provider))
                await s.execute(
                    insert(Model).values(provider_id=pid, name=model).on_conflict_do_nothing()
                )
                mid = await s.scalar(
                    select(Model.id).where(Model.provider_id == pid, Model.name == model)
                )
                s.add(
                    RoutingPolicy(
                        team_id=team_id,
                        priority=priority,
                        model_id=mid,
                        strategy=strategy,
                        weight=weight,
                    )
                )
            return True
