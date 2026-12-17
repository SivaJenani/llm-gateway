from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from redis.asyncio import Redis

from .api import admin, chat
from .config import Settings
from .core.circuit_breaker import Breaker
from .core.logging import RequestLoggingMiddleware, configure_logging
from .db import Database
from .providers import build_route
from .repository import Repository


def create_app(settings: Settings | None = None, redis=None, route=None) -> FastAPI:
    configure_logging()
    settings = settings or Settings()
    route = route if route is not None else build_route(settings)
    if not route:
        raise ValueError("Configure at least one provider in PROVIDER_ORDER")
    db = Database(settings.database_url)
    redis = redis or Redis.from_url(settings.redis_url, decode_responses=True)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await db.migrate()
        yield
        await redis.aclose()
        await db.dispose()

    app = FastAPI(title="LLM Gateway", version="1.0.0", lifespan=lifespan)
    app.add_middleware(RequestLoggingMiddleware)
    app.state.settings = settings
    app.state.repo = Repository(db.session_factory)
    app.state.db = db
    app.state.redis = redis
    app.state.route = route
    app.state.breaker = Breaker(redis, settings.breaker_threshold, settings.breaker_cooldown)

    app.include_router(chat.router)
    app.include_router(admin.router)

    web_dir = Path(__file__).with_name("web")
    app.mount("/chat-assets", StaticFiles(directory=web_dir), name="chat-assets")

    @app.get("/", include_in_schema=False)
    async def chat_page() -> FileResponse:
        return FileResponse(web_dir / "index.html")

    @app.get("/health")
    async def health():
        return {"status": "ok", "providers": [a.name for a in app.state.route]}

    @app.get("/metrics")
    async def metrics_endpoint():
        # Restrict this route at the reverse proxy in production.
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app
