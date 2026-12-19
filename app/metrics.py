from contextlib import contextmanager
from contextvars import ContextVar

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest

from .core.logging import request_id

REQUESTS = Counter("gateway_requests_total", "Gateway requests", ["provider", "status"])
FALLBACKS = Counter(
    "gateway_fallbacks_total", "Requests served by a fallback provider", ["provider"]
)
TOKENS = Counter("gateway_tokens_total", "Tokens processed", ["provider", "kind"])
COST = Counter("gateway_cost_usd_total", "Estimated spend in USD", ["provider"])
LATENCY = Histogram("gateway_latency_seconds", "Provider routing duration", ["provider"])
ERRORS = Counter("gateway_errors_total", "Failed upstream attempts", ["provider"])
HTTP = Counter("gateway_chat_http_total", "Chat HTTP responses", ["status"])
tracer = ContextVar[trace.Tracer]("gateway_tracer", default=trace.NoOpTracer())


def configure_tracing(endpoint: str) -> TracerProvider:
    provider = TracerProvider(resource=Resource.create({"service.name": "llm-gateway"}))
    provider.add_span_processor(
        BatchSpanProcessor(
            OTLPSpanExporter(endpoint=endpoint, timeout=3), schedule_delay_millis=1000
        )
    )
    return provider


class ChatTelemetry:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] != "/v1/chat/completions":
            return await self.app(scope, receive, send)
        active = scope["app"].state.tracer
        token = tracer.set(active)
        try:
            with active.start_as_current_span(
                "chat.completions",
                kind=trace.SpanKind.SERVER,
                attributes={"request_id": request_id.get()},
                record_exception=False,
                set_status_on_exception=False,
            ) as span:
                started = False

                async def report(message):
                    nonlocal started
                    if message["type"] == "http.response.start":
                        started = True
                        status = message["status"]
                        HTTP.labels(str(status)).inc()
                        span.set_attribute("http.response.status_code", status)
                        if status >= 500:
                            span.set_status(trace.StatusCode.ERROR)
                    await send(message)

                try:
                    await self.app(scope, receive, report)
                except Exception:
                    span.set_status(trace.StatusCode.ERROR)
                    if not started:
                        HTTP.labels("500").inc()
                    raise
        finally:
            tracer.reset(token)


@contextmanager
def provider_attempt(adapter, attempt, fallback_reason):
    attributes = {
        "provider": adapter.name,
        "model": getattr(adapter, "model", "unknown"),
        "attempt": attempt,
        "fallback_reason": fallback_reason or "",
    }
    with tracer.get().start_as_current_span(
        "provider.attempt",
        kind=trace.SpanKind.CLIENT,
        attributes=attributes,
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        try:
            yield span
        except Exception as exc:
            ERRORS.labels(adapter.name).inc()
            span.set_status(trace.StatusCode.ERROR)
            span.set_attribute("error.type", getattr(exc, "reason", type(exc).__name__))
            raise


async def scrape(state):
    # Recompute expiring and monthly values on every scrape, even when traffic stops.
    registry = CollectorRegistry()
    for status in ("200", "500", "502", "503"):
        HTTP.labels(status)
    circuits = Gauge(
        "gateway_circuit_open", "One while a provider is skipped", ["provider"], registry=registry
    )
    budgets = Gauge(
        "gateway_budget_ratio",
        "Monthly spend including reservations / limit",
        ["team_id"],
        registry=registry,
    )
    for adapter in state.route:
        circuits.labels(adapter.name).set(int(await state.breaker.is_open(adapter.name)))
        ERRORS.labels(adapter.name)
        FALLBACKS.labels(adapter.name)
        REQUESTS.labels(adapter.name, "ok")
        LATENCY.labels(adapter.name)
        COST.labels(adapter.name)
        for kind in ("prompt", "completion"):
            TOKENS.labels(adapter.name, kind)
    for team_id, ratio in await state.repo.budget_ratios():
        budgets.labels(str(team_id)).set(float(ratio))
    return generate_latest() + generate_latest(registry)
