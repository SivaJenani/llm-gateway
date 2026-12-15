import fakeredis.aioredis
import httpx
import pytest

from app.config import Settings
from app.core.errors import ProviderError
from app.main import create_app


class Fake:
    """Fake provider adapter. `outcomes` is consumed one per call: a str is a
    success, an Exception is raised."""

    def __init__(self, name, outcomes):
        self.name, self.outcomes, self.calls = name, list(outcomes), 0

    async def complete(self, messages, max_tokens, timeout):
        self.calls += 1
        o = self.outcomes.pop(0) if self.outcomes else ProviderError("exhausted", 500)
        if isinstance(o, Exception):
            raise o
        return {
            "text": o,
            "prompt_tokens": 10,
            "completion_tokens": 20,
            "model": f"{self.name}-model",
        }


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr("app.core.fallback.backoff", lambda *a: 0)


@pytest.fixture
def settings():
    return Settings(
        database_url="sqlite+aiosqlite:///:memory:",
        admin_token="admin-secret",
        openai_input_price=1.0,
        openai_output_price=2.0,
        anthropic_input_price=3.0,
        anthropic_output_price=4.0,
        max_attempts=2,
        breaker_threshold=3,
        breaker_cooldown=30,
    )


@pytest.fixture
async def make_client(settings):
    clients = []

    async def _make(route):
        redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        app = create_app(settings, redis=redis, route=route)
        await app.state.db.create_all()
        c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        clients.append((c, app))
        return c, app

    yield _make
    for c, app in clients:
        await c.aclose()
        await app.state.db.dispose()


ADMIN = {"X-Admin-Token": "admin-secret"}


async def provision(client, budget=None, rpm=60):
    t = await client.post(
        "/admin/teams", json={"name": "team-a", "monthly_budget_usd": budget}, headers=ADMIN
    )
    k = await client.post(
        "/admin/keys", json={"team_id": t.json()["id"], "rpm_limit": rpm}, headers=ADMIN
    )
    return t.json()["id"], {"Authorization": f"Bearer {k.json()['api_key']}"}
