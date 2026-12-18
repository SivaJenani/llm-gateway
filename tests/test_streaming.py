import asyncio
import json
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import select

from app.models import UsageLog
from app.providers.anthropic_adapter import AnthropicAdapter
from app.providers.ollama_adapter import OllamaAdapter
from app.providers.openai_adapter import OpenAIAdapter

from .conftest import ADMIN, Fake, provision

CHAT = "/v1/chat/completions"
BODY = {
    "messages": [{"role": "user", "content": "Hello"}],
    "stream": True,
    "stream_options": {"include_usage": True},
}
OPENAI = "https://api.openai.com/v1/chat/completions"
OLLAMA = "http://local.test/api/chat"


def sse(*events):
    return "".join(
        "data: " + (json.dumps(event) if isinstance(event, dict) else event) + "\n\n"
        for event in events
    )


@pytest.mark.parametrize("visible", [False, True])
async def test_stream_failure_boundary(visible, respx_mock, make_client):
    role = {"choices": [{"delta": {"role": "assistant"}}]}
    token = {"choices": [{"delta": {"content": "first"}}]}
    primary = respx_mock.post(OPENAI).respond(200, text=sse(role, token) if visible else sse(role))
    backup = None
    if not visible:
        backup = respx_mock.post(OLLAMA).respond(
            200,
            text=json.dumps(
                {
                    "message": {"content": "backup"},
                    "done": True,
                    "prompt_eval_count": 4,
                    "eval_count": 2,
                }
            )
            + "\n",
        )
    c, app = await make_client(
        [OpenAIAdapter("secret", "one"), OllamaAdapter("http://local.test", "two")]
    )
    _, headers = await provision(c)
    r = await c.post(CHAT, json=BODY, headers=headers)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    assert primary.call_count == (1 if visible else 2)
    assert (backup.call_count if backup else 0) == (0 if visible else 1)
    assert ("[DONE]" in r.text) == (not visible)
    async with app.state.db.session_factory() as session:
        usage = (await session.scalars(select(UsageLog))).one()
        if visible:
            assert "upstream_error" in r.text and '"content": "first"' in r.text
            assert (
                usage.status == "partial" and usage.usage_estimated and usage.completion_tokens > 0
            )
        else:
            assert '"content": "backup"' in r.text and '"total_tokens": 6' in r.text
            assert usage.fallback_used and usage.status == "ok" and usage.completion_tokens == 2


async def test_stream_early_http_error(make_client, respx_mock):
    respx_mock.post(OPENAI).respond(400)
    c, _ = await make_client([OpenAIAdapter("key", "one")])
    _, headers = await provision(c)
    r = await c.post(CHAT, json=BODY, headers=headers)
    assert r.status_code == 400 and r.headers["content-type"].startswith("application/json")


async def test_anthropic_stream_translation(make_client, respx_mock):
    respx_mock.post("https://api.anthropic.com/v1/messages").respond(
        200,
        text=sse(
            {"type": "message_start", "message": {"model": "a", "usage": {"input_tokens": 2}}},
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "hello"}},
            {
                "type": "message_delta",
                "delta": {"stop_reason": "max_tokens"},
                "usage": {"output_tokens": 1},
            },
            {"type": "message_stop"},
        ),
    )
    c, _ = await make_client([AnthropicAdapter("key", "a")])
    _, headers = await provision(c)
    r = await c.post(CHAT, json=BODY, headers=headers)
    assert (
        '"finish_reason": "length"' in r.text
        and '"total_tokens": 3' in r.text
        and "[DONE]" in r.text
    )


@pytest.mark.parametrize("emit_first", [False, True])
async def test_asgi_disconnect_closes_upstream(emit_first, make_client):
    waiting = asyncio.Event()
    closed = asyncio.Event()

    class Slow(Fake):
        model = "slow-model"

        @asynccontextmanager
        async def stream(self, *args):
            async def events():
                if emit_first:
                    yield {"text": "partial", "prompt": 3}
                waiting.set()
                await asyncio.Event().wait()

            try:
                yield events()
            finally:
                closed.set()

    c, app = await make_client([Slow("slow", []), Fake("backup", [])])
    _, headers = await provision(c)
    body = json.dumps(BODY).encode()
    sent = []

    async def send(event):
        sent.append(event)

    async def receive():
        if not getattr(receive, "read", False):
            receive.read = True
            return {"type": "http.request", "body": body}
        await waiting.wait()
        return {"type": "http.disconnect"}

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": CHAT,
        "raw_path": CHAT.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [
            (b"content-type", b"application/json"),
            (b"authorization", headers["Authorization"].encode()),
        ],
        "client": ("127.0.0.1", 1234),
        "server": ("test", 80),
    }
    await asyncio.wait_for(app(scope, receive, send), 2)
    assert closed.is_set()
    async with app.state.db.session_factory() as session:
        row = (await session.scalars(select(UsageLog))).one()
        assert row.provider == "slow" and row.status in ("cancelled", "partial")
        if emit_first:
            assert row.completion_tokens > 0 and row.prompt_tokens == 3


async def test_swappable_routing_policy(make_client, settings, monkeypatch):
    settings.model_prices = {"a/m": (5, 5), "b/m": (1, 1)}
    a, b = Fake("a", ["ok"] * 5), Fake("b", ["ok"] * 5)
    a.model = b.model = "m"
    c, app = await make_client([a, b])
    team, headers = await provision(c)
    url = f"/admin/teams/{team}/routing-policy"
    entries = [{"provider": "a", "weight": 1}, {"provider": "b", "weight": 10}]
    assert (await c.put(url, json={"providers": entries}, headers=headers)).status_code == 401
    monkeypatch.setattr("app.core.routing.random.expovariate", lambda weight: 1 / weight)
    async with app.state.db.session_factory() as session:
        from app.models import ApiKey

        key = (await session.scalars(select(ApiKey))).one()
    for name, ms in [("a", 500), ("b", 10)]:
        await app.state.repo.log_usage(
            team_id=team, api_key_id=key.id, status="ok", provider=name, model="m", latency_ms=ms
        )
    for strategy, expected in [
        ("priority", "a"),
        ("cost", "b"),
        ("latency", "b"),
        ("weighted", "b"),
    ]:
        policy = await c.put(url, headers=ADMIN, json={"providers": entries, "strategy": strategy})
        assert policy.status_code == 200
        result = await c.post(CHAT, headers=headers, json={**BODY, "stream": False})
        assert result.json()["gateway"]["provider"] == expected


async def test_openai_success_sse(make_client, respx_mock):
    upstream = respx_mock.post(OPENAI).respond(
        200,
        text=sse(
            {"model": "served", "choices": [{"delta": {"content": "live"}}]},
            {"choices": [{"delta": {}, "finish_reason": "length"}]},
            {"choices": [], "usage": {"prompt_tokens": 2, "completion_tokens": 1}},
            "[DONE]",
        ),
    )
    client, _ = await make_client([OpenAIAdapter("key", "one")])
    _, headers = await provision(client)
    reply = await client.post(CHAT, json=BODY, headers=headers)
    assert json.loads(upstream.calls.last.request.content)["stream"] is True
    assert reply.text.endswith("data: [DONE]\n\n")
    assert '"content": "live"' in reply.text and '"total_tokens": 3' in reply.text
