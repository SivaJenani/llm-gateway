import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from redis.asyncio import Redis

from .api import admin, chat
from .config import Settings
from .core.circuit_breaker import Breaker
from .db import Database
from .providers import build_route

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


def create_app(settings: Settings | None = None, redis=None, route=None) -> FastAPI:
    settings = settings or Settings()
    db = Database(settings.database_url)
    redis = redis or Redis.from_url(settings.redis_url, decode_responses=True)
    route = route if route is not None else build_route(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await db.create_all()
        if not app.state.route:
            logging.getLogger("gateway").warning("No providers configured. Check your .env")
        yield
        await redis.aclose()
        await db.dispose()

    app = FastAPI(title="LLM Gateway", version="1.0.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.db = db
    app.state.redis = redis
    app.state.route = route
    app.state.breaker = Breaker(redis, settings.breaker_threshold, settings.breaker_cooldown)

    app.include_router(chat.router)
    app.include_router(admin.router)

    @app.get("/health")
    async def health():
        return {"status": "ok", "providers": [a.name for a in app.state.route]}

    @app.get("/metrics")
    async def metrics_endpoint():
        # Restrict this route at the reverse proxy in production.
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app
