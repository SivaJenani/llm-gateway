import asyncio
import os
import time
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from redis.asyncio import Redis

from app.core.rate_limit import check_rate_limit

from .conftest import ADMIN, Fake, provision

CHAT = "/v1/chat/completions"
BODY = {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 4}


async def test_expired_key_and_roles(make_client, settings):
    settings.audit_token = "read-only"
    client, _ = await make_client([Fake("ollama", ["ok"])])
    team, client_headers = await provision(client)
    read = {"X-Admin-Token": settings.audit_token}
    assert (await client.get("/admin/usage", headers=read)).status_code == 200
    assert (
        await client.post("/admin/keys", headers=read, json={"team_id": team})
    ).status_code == 403
    assert (await client.get("/metrics", headers=client_headers)).status_code == 401
    assert (await client.post(CHAT, headers=ADMIN, json=BODY)).status_code == 401
    issued = await client.post(
        "/admin/keys", headers=ADMIN, json={"team_id": team, "expires_at": "2000-01-01T00:00:00Z"}
    )
    assert issued.status_code == 201 and issued.headers["cache-control"] == "no-store"
    assert (
        await client.post(
            CHAT, headers={"Authorization": "Bearer " + issued.json()["api_key"]}, json=BODY
        )
    ).status_code == 401


@pytest.mark.parametrize("limit", ["key_tokens", "team_tokens", "team_requests"])
async def test_quota_scopes(limit, settings, make_client):
    settings.team_tpm_limit = 45 if limit == "team_tokens" else 1000
    settings.team_rpm_limit = 1 if limit == "team_requests" else 10
    c, _ = await make_client([Fake("ollama", ["ok", "ok"])])
    team, original = await provision(c)
    issued = await c.post("/admin/keys", headers=ADMIN, json={"team_id": team, "tpm_limit": 45})
    second = {"Authorization": "Bearer " + issued.json()["api_key"]}
    assert (
        await c.post(CHAT, json=BODY, headers=second if limit == "key_tokens" else original)
    ).status_code == 200
    denied = await c.post(CHAT, json=BODY, headers=second)
    assert denied.status_code == 429 and 1 <= int(denied.headers["Retry-After"]) <= 60


async def test_limits_and_exact_cors(settings, make_client):
    settings.max_body_bytes = 160
    c, _ = await make_client([Fake("ollama", ["ok"])])
    _, headers = await provision(c)
    request = dict(BODY, max_tokens=9000)
    assert (await c.post(CHAT, json=request, headers=headers)).status_code == 422

    async def chunks():
        yield b"x" * 100
        yield b"x" * 100

    assert (await c.post(CHAT, content=chunks(), headers=headers)).status_code == 413
    for origin, allowed in [(settings.dashboard_origin, True), ("https://other.example", False)]:
        response = await c.options(
            CHAT, headers={"Origin": origin, "Access-Control-Request-Method": "POST"}
        )
        assert (response.headers.get("access-control-allow-origin") == origin) == allowed


async def test_model_specific_accounting(settings, make_client):
    settings.model_prices = {"openai/openai-model": (5, 10)}
    c, _ = await make_client([Fake("openai", ["ok"])])
    _, headers = await provision(c)
    r = await c.post(CHAT, headers=headers, json=BODY)
    assert r.json()["gateway"]["cost_usd"] == (10 * 5 + 20 * 10) / 1_000_000


@pytest.fixture
def fixed_window(monkeypatch):
    clock = Mock()
    clock.time.return_value = time.time()
    monkeypatch.setattr("app.core.rate_limit.time", clock)


async def test_redis_atomic_admission(settings, fixed_window):
    url = os.getenv("TEST_REDIS_URL")
    if not url:
        pytest.skip("Set TEST_REDIS_URL to exercise Redis")
    settings.team_rpm_limit = 1
    team = uuid4().int
    async with Redis.from_url(url) as redis:

        async def admit(key):
            await check_rate_limit(
                redis,
                {"team_id": team, "key_id": key, "rpm_limit": 10, "tpm_limit": 100},
                settings,
                10,
            )

        results = await asyncio.gather(
            *(admit(team + i) for i in range(10)), return_exceptions=True
        )
        assert results.count(None) == 1
        assert sum(isinstance(r, HTTPException) and r.status_code == 429 for r in results) == 9


async def test_rejected_team_tokens_leave_all_counters_unchanged(settings, fixed_window):
    url = os.getenv("TEST_REDIS_URL")
    if not url:
        pytest.skip("Set TEST_REDIS_URL to exercise Redis")
    team = uuid4().int
    settings.team_tpm_limit = 10
    settings.team_rpm_limit = 2
    auth = {"team_id": team, "key_id": team, "rpm_limit": 1, "tpm_limit": 10}
    async with Redis.from_url(url) as redis:
        await check_rate_limit(redis, auth, settings, 6)
        second = {**auth, "key_id": team + 1}
        with pytest.raises(HTTPException) as denied:
            await check_rate_limit(redis, second, settings, 7)
        assert denied.value.status_code == 429
        assert 1 <= int(denied.value.headers["Retry-After"]) <= 60
        await check_rate_limit(redis, second, settings, 4)
