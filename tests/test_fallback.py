import pytest

from app.core.circuit_breaker import Breaker
from app.core.errors import AllProvidersFailed, ProviderError
from app.core.fallback import execute

from .conftest import Fake

MSGS = [{"role": "user", "content": "hi"}]


async def test_primary_success_no_fallback():
    a, b = Fake("a", ["ok"]), Fake("b", ["unused"])
    r = await execute([a, b], MSGS, 10)
    assert r["provider"] == "a" and r["fallback_used"] is False and b.calls == 0


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504, 529, None])
async def test_retryable_error_retries_then_falls_back(status):
    a = Fake("a", [ProviderError("x", status)] * 2)
    b = Fake("b", ["ok"])
    r = await execute([a, b], MSGS, 10, attempts=2)
    assert a.calls == 2  # retried once
    assert r["provider"] == "b" and r["fallback_used"] is True


async def test_retry_succeeds_without_fallback():
    a = Fake("a", [ProviderError("x", 503), "ok"])
    b = Fake("b", ["unused"])
    r = await execute([a, b], MSGS, 10, attempts=2)
    assert r["provider"] == "a" and r["fallback_used"] is False and a.calls == 2


@pytest.mark.parametrize("status", [400, 422])
async def test_client_error_raised_immediately(status):
    a, b = Fake("a", [ProviderError("bad", status)]), Fake("b", ["ok"])
    with pytest.raises(ProviderError):
        await execute([a, b], MSGS, 10)
    assert a.calls == 1 and b.calls == 0


@pytest.mark.parametrize("status", [401, 403])
async def test_auth_error_not_retried_but_falls_back(status):
    a, b = Fake("a", [ProviderError("bad key", status)]), Fake("b", ["ok"])
    r = await execute([a, b], MSGS, 10, attempts=3)
    assert a.calls == 1  # no retries on a misconfigured key
    assert r["provider"] == "b"


async def test_all_fail():
    a, b = Fake("a", [ProviderError("x", 503)] * 2), Fake("b", [ProviderError("y", 500)] * 2)
    with pytest.raises(AllProvidersFailed):
        await execute([a, b], MSGS, 10)


async def test_backup_retry_preserves_cause_of_switch():
    primary = Fake("primary", [ProviderError("bad credentials", 401)])
    backup = Fake("backup", [ProviderError("busy", 429), "ok"])
    result = await execute([primary, backup], MSGS, 10)
    assert result["attempts"] == 3
    assert result["fallback_reason"] == "primary:http_401"


async def test_retry_after_is_honored(monkeypatch):
    seen = []
    monkeypatch.setattr("app.core.fallback.backoff", lambda attempt, ra: seen.append(ra) or 0)
    a = Fake("a", [ProviderError("rl", 429, retry_after=7), "ok"])
    await execute([a], MSGS, 10, attempts=2)
    assert seen == [7]


async def test_circuit_breaker_opens_and_skips():
    import fakeredis.aioredis

    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    breaker = Breaker(redis, threshold=2, cooldown=30)
    a = Fake("a", [ProviderError("x", 503)] * 10)
    b = Fake("b", ["ok"] * 10)
    await execute([a, b], MSGS, 10, attempts=2, breaker=breaker)
    assert await breaker.is_open("a")
    calls_before = a.calls
    r = await execute([a, b], MSGS, 10, attempts=2, breaker=breaker)
    assert a.calls == calls_before  # skipped while open
    assert r["provider"] == "b"
