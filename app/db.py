from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from .models import Base


class Database:
    def __init__(self, url: str):
        kwargs = {}
        if url.startswith("sqlite"):
            from sqlalchemy.pool import StaticPool

            kwargs = {"poolclass": StaticPool, "connect_args": {"check_same_thread": False}}
        self.engine = create_async_engine(url, **kwargs)
        self.session_factory = async_sessionmaker(self.engine, expire_on_commit=False)

    async def create_all(self) -> None:
        # Fine for a first version. Move to Alembic migrations for production.
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def dispose(self) -> None:
        await self.engine.dispose()
