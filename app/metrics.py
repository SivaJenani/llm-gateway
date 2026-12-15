from prometheus_client import Counter, Histogram

REQUESTS = Counter("gateway_requests_total", "Gateway requests", ["provider", "status"])
FALLBACKS = Counter(
    "gateway_fallbacks_total", "Requests served by a fallback provider", ["provider"]
)
TOKENS = Counter("gateway_tokens_total", "Tokens processed", ["provider", "kind"])
COST = Counter("gateway_cost_usd_total", "Estimated spend in USD", ["provider"])
LATENCY = Histogram("gateway_latency_seconds", "End-to-end request latency", ["provider"])
