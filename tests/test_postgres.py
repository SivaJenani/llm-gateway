import asyncio
import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import RoutingPolicy
from app.repository import BudgetExceeded, Repository
from app.seed import seed_catalog


@pytest.fixture
async def pg():
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to run PostgreSQL integration tests")
    schema = "gateway_test_" + uuid4().hex
    admin = create_async_engine(url)
    async with admin.begin() as conn:
        await conn.execute(text(f"CREATE SCHEMA {schema}"))
    engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
    try:
        yield engine
    finally:
        await engine.dispose()
        async with admin.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        await admin.dispose()


async def migrate(engine, operation, revision):
    async with engine.begin() as conn:

        def run(sync):
            config = Config("alembic.ini")
            config.attributes["connection"] = sync
            operation(config, revision)

        await conn.run_sync(run)


async def test_postgres_legacy_adoption_and_roundtrip(pg):
    await migrate(pg, command.upgrade, "0001_gateway")
    repo = Repository(async_sessionmaker(pg, expire_on_commit=False))
    team = await repo.create_team("existing-team", None)
    # Insert using the historical schema before key expiry and TPM fields existed.
    async with pg.begin() as conn:
        key_id = await conn.scalar(
            text(
                "INSERT INTO api_keys(team_id,key_hash,prefix,rpm_limit,is_active,created_at) VALUES (:team,:digest,'gw-test',20,true,now()) RETURNING id"
            ),
            {"team": team.id, "digest": "a" * 64},
        )
    async with pg.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO usage_logs(team_id,api_key_id,status,prompt_tokens,completion_tokens,cost_usd,latency_ms,fallback_used,created_at) VALUES(:team,:key,'ok',0,0,0,0,false,now())"
            ),
            {"team": team.id, "key": key_id},
        )
    async with pg.begin() as conn:
        await conn.execute(text("DROP TABLE alembic_version"))
    await migrate(pg, command.upgrade, "head")
    assert (await repo.active_key("a" * 64)).team_id == team.id
    await migrate(pg, command.downgrade, "0001_gateway")
    assert (await repo.usage(team.id))[0]["requests"] == 1
    await migrate(pg, command.downgrade, "base")
    async with pg.connect() as conn:
        names = await conn.run_sync(lambda c: inspect(c).get_table_names())
        assert set(names) <= {"alembic_version"}
    await migrate(pg, command.upgrade, "head")
    async with pg.connect() as conn:
        indices = await conn.run_sync(lambda c: inspect(c).get_indexes("usage_logs"))
        assert any(ix["column_names"] == ["team_id", "created_at"] for ix in indices)


async def test_postgres_seed_tenant_usage_and_revocation(pg):
    await migrate(pg, command.upgrade, "head")
    sessions = async_sessionmaker(pg, expire_on_commit=False)
    await seed_catalog(sessions, "local")
    await seed_catalog(sessions, "local")
    async with sessions() as session:
        assert len((await session.scalars(select(RoutingPolicy))).all()) == 1
    repo = Repository(sessions)
    start = datetime.now(timezone.utc)
    end = start + timedelta(minutes=1)
    for n in (1, 2):
        team = await repo.create_team(f"team-{n}", 1)
        key = await repo.issue_key(team.id, str(n) * 64, "gw-test", 30)
        for when in (start, end):
            await repo.log_usage(
                team_id=team.id,
                api_key_id=key.id,
                provider="ollama",
                status="ok",
                created_at=when,
                cost_usd=1,
                prompt_tokens=n,
                fallback_used=True,
            )
        assert await repo.budget_exhausted(team.id)
        assert await repo.revoke_key(key.id)
        assert await repo.active_key(str(n) * 64) is None
    rows = await repo.usage(team.id, start, end)
    assert [(r["requests"], r["tokens"], r["fallback_served"]) for r in rows] == [(1, 2, 1)]


async def test_concurrent_budget_reservations(pg):
    await migrate(pg, command.upgrade, "head")
    repo = Repository(async_sessionmaker(pg, expire_on_commit=False))
    team = await repo.create_team("limited", 1.0)
    key = await repo.issue_key(team.id, "a" * 64, "gw-test", 20)
    results = await asyncio.gather(
        *(repo.reserve_budget(team.id, key.id, 0.75) for _ in range(10)), return_exceptions=True
    )
    assert sum(isinstance(result, BudgetExceeded) for result in results) == 9
    reservation = next(result for result in results if isinstance(result, int))
    await repo.log_usage(reservation_id=reservation, status="failed")
    replacement = await repo.reserve_budget(team.id, key.id, 0.75)
    await repo.log_usage(reservation_id=replacement, status="ok", cost_usd=0.75)
    assert await repo.reserve_budget(team.id, key.id, 0.25)
    assert await repo.budget_exhausted(team.id)
    with pytest.raises(BudgetExceeded):
        await repo.reserve_budget(team.id, key.id, 0.0)


async def test_team_policy_replacement_postgres(pg):
    await migrate(pg, command.upgrade, "head")
    repo = Repository(async_sessionmaker(pg, expire_on_commit=False))
    team = await repo.create_team("policy-test", None)
    key = await repo.issue_key(team.id, "b" * 64, "gw-test", 20)
    other = await repo.create_team("other", None)
    await repo.issue_key(other.id, "c" * 64, "gw-other", 10)
    entries = [("openai", "model-a", 1), ("ollama", "model-b", 3)]
    assert await repo.replace_policy(team.id, "weighted", entries)
    assert (await repo.key_with_policy("c" * 64))["policy"] == []
    auth = await repo.key_with_policy("b" * 64)
    assert [(r.provider, r.model, r.weight) for r in auth["policy"]] == entries
    assert [(r.provider, r.weight) for r in await repo.routing_policy(team.id)] == [
        ("openai", 1),
        ("ollama", 3),
    ]
    assert await repo.replace_policy(team.id, "latency", entries[::-1])
    updated = await repo.key_with_policy("b" * 64)
    assert [(r.provider, r.strategy) for r in updated["policy"]] == [
        ("ollama", "latency"),
        ("openai", "latency"),
    ]
    assert [r.strategy for r in await repo.routing_policy(team.id)] == ["latency", "latency"]
    assert await repo.replace_policy(team.id, "priority", [])
    assert not await repo.routing_policy(team.id)
    assert (await repo.key_with_policy("b" * 64))["policy"] == []
    await repo.revoke_key(key.id)
    assert await repo.key_with_policy("b" * 64) is None


async def test_personal_dashboard_postgres(pg):
    await migrate(pg, command.upgrade, "head")
    repo = Repository(async_sessionmaker(pg, expire_on_commit=False))
    team = await repo.register("alice", "test-hash", 1.0)
    key = await repo.issue_key(team, "d" * 64, "gw-demo", 60)
    reservation = await repo.reserve_budget(team, key.id, 0.75)
    pending = await repo.dashboard(team)
    assert pending["requests"] == 0 and pending["reserved"] == 0.75
    await repo.log_usage(reservation_id=reservation, status="ok", cost_usd=0.5, prompt_tokens=8)
    summary = await repo.dashboard(team)
    assert summary["tokens"] == 8 and summary["spent"] == 0.5
    assert summary["reserved"] == 0
    assert summary["keys"][0]["prefix"] == "gw-demo"
    assert "key_hash" not in summary["keys"][0]
