from unittest.mock import AsyncMock, Mock

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from app.core.errors import ProviderError

from .conftest import ADMIN, Fake, provision


@pytest.mark.parametrize("failed", ["redis", "postgres"])
async def test_readiness_checks_dependencies(make_client, monkeypatch, failed):
    client, app = await make_client([Fake("primary", [])])
    assert (await client.get("/ready")).json() == {
        "status": "ready",
        "postgres": True,
        "redis": True,
    }
    error = ConnectionError("private detail")
    with monkeypatch.context() as patch:
        if failed == "redis":
            patch.setattr(app.state.redis, "ping", AsyncMock(side_effect=error))
        else:
            patch.setattr(app.state.db, "engine", Mock(connect=Mock(side_effect=error)))
        response = await client.get("/ready")
        assert response.status_code == 503
        assert response.json()[failed] is False
        assert "private detail" not in response.text
        assert (await client.get("/health")).status_code == 200


async def test_attempt_spans_and_fallback_metrics(make_client):
    primary = Fake("observed", [ProviderError("private error", 503)] * 2)
    primary.model = "expected"
    client, app = await make_client([primary, Fake("secondary", ["secret output"])])
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    app.state.tracer = provider.get_tracer("test")
    _, headers = await provision(client)
    result = await client.post(
        "/v1/chat/completions",
        headers=headers,
        json={"messages": [{"role": "user", "content": "secret prompt"}]},
    )
    assert result.status_code == 200
    first, retry, backup, root = exporter.get_finished_spans()
    for span in (first, retry, backup):
        assert span.parent.span_id == root.context.span_id
        assert span.name == "provider.attempt"
    assert first.status.status_code == StatusCode.ERROR
    assert first.attributes["model"] == "expected"
    assert retry.attributes["attempt"] == 2
    assert backup.attributes["provider"] == "secondary"
    assert backup.attributes["fallback_reason"] == "observed:http_503"
    assert root.attributes["request_id"] == result.headers["x-request-id"]
    traces = "".join(span.to_json() for span in exporter.get_finished_spans())
    for value in ("secret prompt", "private error", "secret output", headers["Authorization"][7:]):
        assert value not in traces
    provider.shutdown()
    app.state.settings.metrics_token = "test-scrape"
    scrape = {"Authorization": "Bearer test-scrape"}
    assert (await client.get("/admin/usage", headers=scrape)).status_code == 401
    assert (await client.get("/metrics", headers=headers)).status_code == 401
    await app.state.breaker.record_failure("observed")
    metrics = (await client.get("/metrics", headers=scrape)).text
    assert 'gateway_circuit_open{provider="observed"} 1.0' in metrics
    assert 'gateway_errors_total{provider="observed"} 2.0' in metrics
    assert 'gateway_fallbacks_total{provider="secondary"}' in metrics
    await app.state.redis.delete("cb:open:observed")
    metrics = (await client.get("/metrics", headers=ADMIN)).text
    assert 'gateway_circuit_open{provider="observed"} 0.0' in metrics
