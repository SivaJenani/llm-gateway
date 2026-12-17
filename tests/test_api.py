from app.core.errors import ProviderError

from .conftest import ADMIN, Fake, provision

BODY = {"messages": [{"role": "user", "content": "hello"}], "model": "ignored-by-gateway"}


async def test_requires_api_key(make_client):
    c, _ = await make_client([Fake("openai", ["ok"])])
    assert (await c.post("/v1/chat/completions", json=BODY)).status_code == 401
    r = await c.post("/v1/chat/completions", json=BODY, headers={"Authorization": "Bearer nope"})
    assert r.status_code == 401


async def test_admin_requires_token(make_client):
    c, _ = await make_client([Fake("openai", ["ok"])])
    assert (await c.get("/admin/usage")).status_code == 401


async def test_happy_path_openai_compatible_response_and_cost(make_client):
    c, _ = await make_client([Fake("openai", ["Hi there"])])
    _, headers = await provision(c)
    r = await c.post("/v1/chat/completions", json=BODY, headers=headers)
    assert r.status_code == 200
    d = r.json()
    assert d["choices"][0]["message"]["content"] == "Hi there"
    assert d["usage"]["total_tokens"] == 30
    assert d["gateway"]["provider"] == "openai" and d["gateway"]["fallback_used"] is False
    # 10 in * $1/M + 20 out * $2/M
    assert d["gateway"]["cost_usd"] == (10 * 1 + 20 * 2) / 1_000_000


async def test_failover_end_to_end(make_client):
    primary = Fake("openai", [ProviderError("down", 503)] * 2)
    fallback = Fake("anthropic", ["from fallback"])
    c, _ = await make_client([primary, fallback])
    _, headers = await provision(c)
    r = await c.post("/v1/chat/completions", json=BODY, headers=headers)
    assert r.status_code == 200
    g = r.json()["gateway"]
    assert g["provider"] == "anthropic" and g["fallback_used"] is True
    usage = (await c.get("/admin/usage", headers=ADMIN)).json()
    assert usage[0]["fallback_served"] == 1


async def test_all_providers_down_returns_502(make_client):
    c, _ = await make_client([Fake("openai", [ProviderError("x", 500)] * 2)])
    _, headers = await provision(c)
    r = await c.post("/v1/chat/completions", json=BODY, headers=headers)
    assert r.status_code == 502


async def test_rate_limit(make_client):
    c, _ = await make_client([Fake("openai", ["ok"] * 5)])
    _, headers = await provision(c, rpm=2)
    codes = [
        (await c.post("/v1/chat/completions", json=BODY, headers=headers)).status_code
        for _ in range(3)
    ]
    assert codes == [200, 200, 429]
    r = await c.post("/v1/chat/completions", json=BODY, headers=headers)
    assert "retry-after" in r.headers


async def test_budget_enforced(make_client):
    # First request fits the projected allowance. Its charge leaves too little for the next reservation.
    c, _ = await make_client([Fake("openai", ["ok"] * 5)])
    _, headers = await provision(c, budget=0.00108)
    assert (await c.post("/v1/chat/completions", json=BODY, headers=headers)).status_code == 200
    assert (await c.post("/v1/chat/completions", json=BODY, headers=headers)).status_code == 402


async def test_revoked_key_rejected(make_client):
    c, _ = await make_client([Fake("openai", ["ok"] * 3)])
    t = await c.post("/admin/teams", json={"name": "t"}, headers=ADMIN)
    k = (await c.post("/admin/keys", json={"team_id": t.json()["id"]}, headers=ADMIN)).json()
    h = {"Authorization": f"Bearer {k['api_key']}"}
    assert (await c.post("/v1/chat/completions", json=BODY, headers=h)).status_code == 200
    await c.delete(f"/admin/keys/{k['id']}", headers=ADMIN)
    assert (await c.post("/v1/chat/completions", json=BODY, headers=h)).status_code == 401


async def test_validation_and_health(make_client):
    c, _ = await make_client([Fake("openai", ["ok"])])
    _, headers = await provision(c)
    r = await c.post("/v1/chat/completions", json={"messages": []}, headers=headers)
    assert r.status_code == 422
    h = (await c.get("/health")).json()
    assert h["providers"] == ["openai"]
