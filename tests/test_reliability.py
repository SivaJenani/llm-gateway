import asyncio
import json

import fakeredis.aioredis
import httpx
import pytest

from app.config import Settings
from app.core.circuit_breaker import Breaker
from app.core.fallback import backoff, execute
from app.providers import build_route
from app.providers.base import retry_after_seconds

from .conftest import Fake, provision

ANTHROPIC = "https://api.anthropic.com/v1/messages"
OPENAI = "https://api.openai.com/v1/chat/completions"
OLLAMA = "http://local.test/api/chat"
MESSAGES = [
    {"role": "system", "content": "first"},
    {"role": "system", "content": "second"},
    {"role": "user", "content": "test message"},
]


async def test_local_ollama_failover(respx_mock):
    settings = Settings(
        _env_file=None,
        admin_token="test",
        ollama_model="local",
        ollama_base_url="http://local.test",
        ollama_backup_url="http://backup.test",
        provider_order="ollama,ollama_backup",
    )
    respx_mock.post(OLLAMA).mock(side_effect=httpx.ConnectError)
    respx_mock.post("http://backup.test/api/chat").respond(
        200, json={"message": {"content": "ok"}, "model": "local"}
    )
    result = await execute(build_route(settings), MESSAGES, 10)
    assert result["provider"] == "ollama_backup" and result["fallback_used"]
    assert result["attempts"] == 3 and result["fallback_reason"] == "ollama:network_error"


def route(order):
    return build_route(
        Settings(
            _env_file=None,
            admin_token="test",
            openai_api_key="key1",
            openai_model="primary",
            anthropic_api_key="key2",
            anthropic_model="backup",
            ollama_base_url="http://local.test",
            ollama_model="local",
            provider_order=order,
        )
    )


@pytest.mark.parametrize(
    ("failure", "attempts", "reason"),
    [
        *[(code, 2, f"http_{code}") for code in (429, 500, 502, 503, 504, 529)],
        (httpx.ReadTimeout, 2, "timeout"),
        (httpx.ConnectError, 2, "network_error"),
        (401, 1, "http_401"),
        (403, 1, "http_403"),
        (404, 1, "http_404"),
    ],
)
async def test_http_failure_then_anthropic(
    failure, attempts, reason, make_client, respx_mock, capsys
):
    primary = respx_mock.post(OPENAI)
    if isinstance(failure, int):
        primary.respond(failure)
    else:
        primary.mock(side_effect=failure)
    backup = respx_mock.post(ANTHROPIC).respond(
        200,
        json={
            "content": [{"type": "text", "text": "hello"}, {"type": "text", "text": "!"}],
            "model": "served-backup",
            "stop_reason": "max_tokens",
            "usage": {"input_tokens": 2, "output_tokens": 3},
        },
    )
    client, _ = await make_client(route("openai,anthropic,ollama"))
    _, headers = await provision(client)
    response = await client.post(
        "/v1/chat/completions", headers=headers, json={"messages": MESSAGES, "max_tokens": 9}
    )
    assert response.status_code == 200
    result = response.json()
    assert result["gateway"]["attempts"] == attempts + 1 and result["gateway"]["fallback_used"]
    assert result["model"] == "served-backup"
    assert result["choices"][0]["message"]["content"] == "hello!"
    assert (
        result["choices"][0]["finish_reason"] == "length" and result["usage"]["total_tokens"] == 5
    )
    assert [str(call.request.url) for call in respx_mock.calls] == [OPENAI] * attempts + [ANTHROPIC]
    request = backup.calls.last.request
    assert request.headers["x-api-key"] == "key2"
    assert json.loads(request.content) == {
        "system": "first\nsecond",
        "messages": MESSAGES[-1:],
        "max_tokens": 9,
        "model": "backup",
    }
    logs = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    answered = next(row for row in logs if row["event"] == "provider_answered")
    assert answered["model"] == result["model"] and answered["provider"] == "anthropic"
    assert answered["fallback_reason"] == f"openai:{reason}"
    assert answered["request_id"] == response.headers["X-Request-ID"]


@pytest.mark.parametrize("status", [400, 422])
async def test_invalid_request_stops_route(status, make_client, respx_mock):
    respx_mock.post(OPENAI).respond(status)
    client, _ = await make_client(route("openai,anthropic"))
    _, headers = await provision(client)
    response = await client.post(
        "/v1/chat/completions", headers=headers, json={"messages": MESSAGES}
    )
    assert response.status_code == status and len(respx_mock.calls) == 1


async def test_all_down_in_configured_order(make_client, respx_mock):
    respx_mock.post(ANTHROPIC).respond(503, headers={"retry-after": "31"})
    respx_mock.post(OLLAMA).respond(200, json={"message": {}})
    respx_mock.post(OPENAI).respond(500)
    client, _ = await make_client(route("anthropic,ollama,openai"))
    _, headers = await provision(client)
    response = await client.post(
        "/v1/chat/completions", headers=headers, json={"messages": MESSAGES}
    )
    assert response.status_code == 502
    assert [str(call.request.url) for call in respx_mock.calls] == [
        ANTHROPIC,
        OLLAMA,
        OLLAMA,
        OPENAI,
        OPENAI,
    ]


async def test_ollama_translation_after_invalid_anthropic_response(respx_mock):
    respx_mock.post(ANTHROPIC).respond(200, json={})
    local = respx_mock.post(OLLAMA).respond(
        200,
        json={
            "model": "local",
            "message": {"content": "hi"},
            "prompt_eval_count": 3,
            "eval_count": 1,
            "done_reason": "length",
        },
    )
    answer = await execute(route("anthropic,ollama"), MESSAGES, 11, attempts=1)
    assert json.loads(local.calls.last.request.content) == {
        "model": "local",
        "messages": MESSAGES,
        "stream": False,
        "options": {"num_predict": 11},
    }
    assert (answer["text"], answer["finish_reason"], answer["completion_tokens"]) == (
        "hi",
        "length",
        1,
    )
    assert answer["fallback_reason"] == "anthropic:http_502"


def test_backoff_and_retry_after(monkeypatch):
    monkeypatch.setattr("app.providers.base.time.time", lambda: 100.0)
    assert retry_after_seconds("Thu, 01 Jan 1970 00:01:45 GMT") == 5
    assert retry_after_seconds("Thu, 01 Jan 1970 00:00:45 GMT") == 0
    for invalid in ("nan", "inf", "-1", "tomorrow", None):
        assert retry_after_seconds(invalid) is None
    assert backoff(2, 0) == 0 and backoff(1, 7) == 7
    monkeypatch.setattr("app.core.fallback.random.uniform", lambda low, high: high)
    assert [backoff(i, None) for i in range(3)] == [0.75, 1.5, 3.0]


async def test_breaker_shared_across_workers_and_recovers():
    server = fakeredis.FakeServer()
    async with (
        fakeredis.aioredis.FakeRedis(server=server) as redis1,
        fakeredis.aioredis.FakeRedis(server=server) as redis2,
    ):
        first, second = (Breaker(redis, threshold=3, cooldown=1) for redis in (redis1, redis2))
        await asyncio.gather(first.record_failure("primary"), second.record_failure("primary"))
        assert not await second.is_open("primary")
        assert await first.record_failure("primary")
        primary, backup = Fake("primary", ["restored"]), Fake("backup", ["ok"])
        result = await execute([primary, backup], MESSAGES, 10, breaker=second)
        assert result["fallback_reason"] == "primary:circuit_open" and primary.calls == 0
        assert 0 < await redis2.pttl("cb:open:primary") <= 1000
        await asyncio.sleep(1.05)
        result = await execute([primary, backup], MESSAGES, 10, breaker=second)
        assert result["provider"] == "primary" and primary.calls == 1
