from uuid import uuid4

from .conftest import Fake


async def test_self_service(make_client, settings):
    settings.signup_budget_usd = 1.0
    client, _ = await make_client([Fake("openai", ["hello"])])
    headers = {"X-Dashboard": "1"}
    credentials = {"username": "Alice", "password": uuid4().hex}
    assert (await client.post("/account/register", json=credentials)).status_code == 403
    client.headers.update(headers)
    assert (await client.get("/account/overview")).status_code == 401
    assert (await client.post("/account/register", json=credentials)).status_code == 201
    assert (await client.post("/account/register", json=credentials)).status_code == 409
    assert (await client.post("/account/keys", json={"days": 0})).status_code == 422
    raw = (await client.post("/account/keys", json={"days": 30})).json()["api_key"]
    chat = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer " + raw},
        json={"messages": [{"role": "user", "content": "hi"}]},
    )
    assert chat.status_code == 200
    overview = await client.get("/account/overview")
    assert raw not in overview.text
    data = overview.json()
    assert data["requests"] == 1 and data["tokens"] == 30
    assert data["budget"] == 1 and data["spent"] > 0
    key_path = f"/account/keys/{data['keys'][0]['id']}"
    assert (await client.patch(key_path, json={"days": 7})).status_code == 200
    cookie = client.cookies.get("gateway_session")
    await client.post("/account/logout")
    assert (
        await client.get("/account/overview", headers={"cookie": "gateway_session=" + cookie})
    ).status_code == 401
    assert (
        await client.post("/account/login", json={**credentials, "password": uuid4().hex})
    ).status_code == 401
    await client.post("/account/register", json={**credentials, "username": "Bob"})
    assert (await client.get("/account/overview")).json()["keys"] == []
    assert (await client.patch(key_path, json={"days": 90})).status_code == 404
    assert (await client.delete(key_path)).status_code == 404
    assert (await client.post("/account/login", json=credentials)).status_code == 200
    assert (await client.delete(key_path)).status_code == 200
    assert (await client.patch(key_path, json={"days": 10})).status_code == 404
    response = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer " + raw},
        json={"messages": [{"role": "user", "content": "hi"}]},
    )
    assert response.status_code == 401
