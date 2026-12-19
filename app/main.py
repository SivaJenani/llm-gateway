import asyncio
import secrets
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from opentelemetry.trace import NoOpTracer
from prometheus_client import CONTENT_TYPE_LATEST
from redis.asyncio import Redis
from sqlalchemy import text

from . import metrics
from .api import admin, chat, dashboard
from .config import Settings
from .core.auth import require_admin
from .core.body_limit import BodyLimitMiddleware
from .core.circuit_breaker import Breaker
from .core.logging import RequestLoggingMiddleware, configure_logging
from .db import Database
from .providers import build_route
from .providers.base import ProviderAdapter
from .repository import Repository


def create_app(settings: Settings | None = None, redis=None, route=None) -> FastAPI:
    configure_logging()
    settings = settings or Settings()
    if route is None:
        route = build_route(settings)
        for adapter in route:
            if adapter.name in {"openai", "anthropic"}:
                model = getattr(adapter, "model", "")
                if f"{adapter.name}/{model}" not in settings.model_prices and not all(
                    settings.price(adapter.name, model)
                ):
                    raise ValueError(f"Configure input and output prices for {adapter.name}")
    if not route:
        raise ValueError("Configure at least one provider in PROVIDER_ORDER")
    db = Database(settings.database_url)
    redis = redis or Redis.from_url(settings.redis_url, decode_responses=True)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with AsyncExitStack() as stack:
            stack.push_async_callback(db.dispose)
            stack.push_async_callback(redis.aclose)
            await db.migrate()
            if settings.otel_exporter_otlp_traces_endpoint:
                provider = metrics.configure_tracing(settings.otel_exporter_otlp_traces_endpoint)
                app.state.tracer = provider.get_tracer("gateway")
                stack.push_async_callback(asyncio.to_thread, provider.shutdown)
            for adapter in route:
                if isinstance(adapter, ProviderAdapter):
                    adapter.client = await stack.enter_async_context(httpx.AsyncClient())
                    stack.callback(setattr, adapter, "client", None)
            yield

    app = FastAPI(title="LLM Gateway", version="1.0.0", lifespan=lifespan)
    app.add_middleware(BodyLimitMiddleware, limit=settings.max_body_bytes)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.dashboard_origin],
        allow_methods=["POST", "GET"],
        allow_headers=["Authorization", "Content-Type"],
        expose_headers=["X-Request-ID", "Retry-After"],
    )
    app.add_middleware(metrics.ChatTelemetry)
    app.add_middleware(RequestLoggingMiddleware)
    app.state.tracer = NoOpTracer()
    app.state.settings = settings
    app.state.repo = Repository(db.session_factory)
    app.state.db = db
    app.state.redis = redis
    app.state.route = route
    app.state.breaker = Breaker(redis, settings.breaker_threshold, settings.breaker_cooldown)

    app.include_router(chat.router)
    app.include_router(admin.router)
    app.include_router(dashboard.router)

    web_dir = Path(__file__).with_name("web")
    app.mount("/chat-assets", StaticFiles(directory=web_dir), name="chat-assets")

    @app.get("/", include_in_schema=False)
    async def chat_page() -> FileResponse:
        return FileResponse(web_dir / "index.html")

    @app.get("/health")
    async def health():
        return {"status": "ok", "providers": [a.name for a in app.state.route]}

    @app.get("/dashboard", include_in_schema=False)
    async def dashboard_page() -> FileResponse:
        return FileResponse(
            web_dir / "dashboard.html",
            headers={
                "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
                "Cache-Control": "no-store",
            },
        )

    @app.get("/ready")
    async def ready(response: Response):
        async def postgres():
            async with db.engine.connect() as conn:
                return await conn.scalar(text("SELECT 1")) == 1

        async def probe(check):
            try:
                async with asyncio.timeout(2):
                    return bool(await check())
            except Exception:
                return False

        pg_ok, redis_ok = await asyncio.gather(probe(postgres), probe(redis.ping))
        healthy = pg_ok and redis_ok
        response.status_code = 200 if healthy else 503
        return {
            "status": "ready" if healthy else "unavailable",
            "postgres": pg_ok,
            "redis": redis_ok,
        }

    @app.get("/metrics")
    async def metrics_endpoint(request: Request):
        supplied = request.headers.get("authorization", "")
        if not settings.metrics_token or not secrets.compare_digest(
            supplied.encode(), ("Bearer " + settings.metrics_token).encode()
        ):
            await require_admin(request, request.headers.get("x-admin-token"))
        return Response(await metrics.scrape(app.state), media_type=CONTENT_TYPE_LATEST)

    return app
