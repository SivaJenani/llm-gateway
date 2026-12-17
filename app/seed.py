"""Seed a demo team and a local route in a migrated PostgreSQL database."""

import asyncio

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from .config import Settings
from .db import Database
from .models import Model, Provider, RoutingPolicy, Team


async def seed_catalog(sessions, model_name: str) -> None:
    async with sessions.begin() as session:
        for table, values in ((Team, {"name": "stage3-demo"}), (Provider, {"name": "ollama"})):
            await session.execute(insert(table).values(**values).on_conflict_do_nothing())
        team_id = (
            await session.execute(select(Team.id).where(Team.name == "stage3-demo"))
        ).scalar_one()
        provider_id = (
            await session.execute(select(Provider.id).where(Provider.name == "ollama"))
        ).scalar_one()
        await session.execute(
            insert(Model).values(provider_id=provider_id, name=model_name).on_conflict_do_nothing()
        )
        model_id = (
            await session.execute(
                select(Model.id).where(Model.provider_id == provider_id, Model.name == model_name)
            )
        ).scalar_one()
        await session.execute(
            insert(RoutingPolicy)
            .values(team_id=team_id, model_id=model_id, priority=0)
            .on_conflict_do_nothing()
        )


async def main():
    settings = Settings()
    db = Database(settings.database_url)
    try:
        await db.migrate()
        await seed_catalog(db.session_factory, settings.ollama_model or "qwen2.5:0.5b")
    finally:
        await db.dispose()


if __name__ == "__main__":
    asyncio.run(main())
