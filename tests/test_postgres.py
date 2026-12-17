import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import RoutingPolicy
from app.repository import Repository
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
    key = await repo.issue_key(team.id, "a" * 64, "gw-test", 20)
    await repo.log_usage(team_id=team.id, api_key_id=key.id, status="ok")
    async with pg.begin() as conn:
        await conn.execute(text("DROP TABLE alembic_version"))
    await migrate(pg, command.upgrade, "head")
    await migrate(pg, command.downgrade, "0001_gateway")
    assert (await repo.active_key("a" * 64)).team_id == team.id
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
