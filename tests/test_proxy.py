import asyncio
import json

import httpx
import pytest
from pydantic import ValidationError

from app.config import Settings
from app.core.errors import ProviderError
from app.main import create_app
from app.providers.openai_adapter import OpenAIAdapter

from .conftest import provision

URL = "https://api.openai.com/v1/chat/completions"
PROMPT = "private-prompt-sentinel"
SECRET = "upstream-key-sentinel"
MESSAGES = [{"role": "user", "content": PROMPT}]


async def test_openai_proxy_contract_and_log_privacy(make_client, respx_mock, capsys):
    adapter = OpenAIAdapter(SECRET, "configured-model")
    route = respx_mock.post(URL).mock(
        side_effect=[
            httpx.Response(503, text=PROMPT),
            httpx.Response(
                200,
                json={
                    "model": "served-model",
                    "choices": [
                        {"message": {"content": "reply-sentinel"}, "finish_reason": "length"}
                    ],
                    "usage": {"prompt_tokens": 2, "completion_tokens": 3},
                },
            ),
        ]
    )
    client, _ = await make_client([adapter])
    _, headers = await provision(client)
    first = await client.post(
        "/v1/chat/completions", headers=headers, json={"messages": MESSAGES, "max_tokens": 7}
    )
    second = await client.post(
        "/v1/chat/completions?secret=query-sentinel",
        headers={"Authorization": "Bearer invalid-key-sentinel"},
        json={"messages": MESSAGES},
    )
    assert first.status_code == 200 and second.status_code == 401
    assert first.headers["X-Request-ID"] != second.headers["X-Request-ID"]
    reply = first.json()
    assert reply["choices"][0] == {
        "index": 0,
        "message": {"role": "assistant", "content": "reply-sentinel"},
        "finish_reason": "length",
    }
    assert reply["usage"]["total_tokens"] == 5 and reply["model"] == "served-model"
    assert route.call_count == 2
    request = route.calls.last.request
    assert request.headers["Authorization"] == f"Bearer {SECRET}"
    assert json.loads(request.content) == {
        "messages": MESSAGES,
        "model": "configured-model",
        "max_tokens": 7,
    }
    assert set(request.extensions["timeout"].values()) == {30.0}

    output = capsys.readouterr().err
    for sensitive in (
        PROMPT,
        SECRET,
        headers["Authorization"].split()[1],
        "reply-sentinel",
        "admin-secret",
        "invalid-key-sentinel",
        "query-sentinel",
    ):
        assert sensitive not in output
    logs = [json.loads(line) for line in output.splitlines()]
    assert all(row["request_id"] for row in logs)
    events = [row["event"] for row in logs if row["request_id"] == first.headers["X-Request-ID"]]
    assert events == ["provider_failed", "provider_answered", "request_completed"]


async def test_total_deadline(respx_mock):
    async def slow_reply(request):
        await asyncio.sleep(1)
        return httpx.Response(200, json={})

    respx_mock.post(URL).mock(side_effect=slow_reply)
    with pytest.raises(ProviderError) as error:
        await OpenAIAdapter(SECRET, "model").complete(MESSAGES, 1, 0.05)
    assert error.value.retryable and error.value.status is None


@pytest.mark.parametrize(
    ("response", "status", "delay"),
    [
        (httpx.Response(429, headers={"retry-after": "3"}), 429, 3),
        (httpx.Response(400), 400, None),
        (httpx.Response(200, text="broken"), 502, None),
        (httpx.Response(200, content=b" " * (2 * 1024 * 1024 + 1)), 502, None),
        (httpx.Response(200, json={"choices": []}), 502, None),
    ],
)
async def test_openai_failures(respx_mock, response, status, delay):
    respx_mock.post(URL).mock(return_value=response)
    with pytest.raises(ProviderError) as error:
        await OpenAIAdapter(SECRET, "model").complete(MESSAGES, 1, 5)
    assert (error.value.status, error.value.retry_after) == (status, delay)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("REQUEST_TIMEOUT", "0"),
        ("REQUEST_TIMEOUT", "inf"),
        ("MAX_ATTEMPTS", "0"),
        ("OPENAI_INPUT_PRICE", "-1"),
        ("PROVIDER_ORDER", "unknown"),
        ("OPENAI_API_KEY", SECRET),
        ("OLLAMA_BASE_URL", "invalid"),
        ("ADMIN_TOKEN", " "),
    ],
)
def test_invalid_environment_fails_fast(monkeypatch, name, value):
    monkeypatch.setenv("ADMIN_TOKEN", "admin-secret")
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None)
    assert SECRET not in str(error.value)


def test_no_configured_route_fails_before_serving():
    with pytest.raises(ValueError, match="at least one provider"):
        create_app(Settings(_env_file=None, admin_token="demo"))
