import asyncio
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request

from .. import metrics
from ..core.auth import authenticate
from ..core.errors import AllProvidersFailed, ProviderError
from ..core.fallback import execute
from ..core.rate_limit import check_rate_limit
from ..core.routing import select_route
from ..repository import BudgetExceeded
from .schemas import ChatCompletion, ChatRequest
from .streaming import ChatStream

router = APIRouter()


class ClientDisconnected(Exception):
    pass


async def with_disconnect(request, operation):
    async def wait_for_disconnect():
        while (await request.receive())["type"] != "http.disconnect":
            pass

    upstream = asyncio.create_task(operation)
    listener = asyncio.create_task(wait_for_disconnect())
    try:
        done, _ = await asyncio.wait((upstream, listener), return_when=asyncio.FIRST_COMPLETED)
        if upstream in done:
            return await upstream
        raise ClientDisconnected
    finally:
        for task in (listener, upstream):
            task.cancel()
        await asyncio.gather(listener, upstream, return_exceptions=True)


@router.post(
    "/v1/chat/completions",
    response_model=ChatCompletion,
    responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}},
)
async def chat(req: ChatRequest, request: Request, auth: dict = Depends(authenticate)):
    st = request.app.state

    # Reserve the input byte allowance, message framing, and requested output.
    messages = [m.model_dump() for m in req.messages]
    input_allowance = 16 + sum(
        16 + len(m.role.encode()) + len(m.content.encode()) for m in req.messages
    )
    await check_rate_limit(st.redis, auth, st.settings, input_allowance + req.max_tokens)
    route = await select_route(st, auth, input_allowance, req.max_tokens)
    prices = {
        adapter.name: st.settings.price(adapter.name, getattr(adapter, "model", ""))
        for adapter in route
    }
    allowed_rates = list(prices.values())
    allowed_rates.extend(
        rate for key, rate in st.settings.model_prices.items() if key.partition("/")[0] in prices
    )
    estimate = max(
        (input_allowance * input_rate + req.max_tokens * output_rate) / 1_000_000
        for input_rate, output_rate in allowed_rates
    )
    try:
        reservation = await st.repo.reserve_budget(auth["team_id"], auth["key_id"], estimate)
    except BudgetExceeded:
        raise HTTPException(402, "Monthly budget exhausted")

    if req.stream:
        return ChatStream(st, route, req, auth, prices, reservation, input_allowance)

    started = time.perf_counter()
    try:
        result = await with_disconnect(
            request,
            execute(
                route,
                messages,
                req.max_tokens,
                timeout=st.settings.request_timeout,
                attempts=st.settings.max_attempts,
                breaker=st.breaker,
            ),
        )
    except ClientDisconnected:
        metrics.REQUESTS.labels("none", "cancelled").inc()
        metrics.LATENCY.labels("none").observe(time.perf_counter() - started)
        await st.repo.log_usage(
            reservation_id=reservation,
            team_id=auth["team_id"],
            api_key_id=auth["key_id"],
            status="cancelled",
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
        raise HTTPException(499, "Client disconnected")
    except (ProviderError, AllProvidersFailed) as e:
        latency_ms = int((time.perf_counter() - started) * 1000)
        await st.repo.log_usage(
            reservation_id=reservation,
            team_id=auth["team_id"],
            api_key_id=auth["key_id"],
            status="failed",
            latency_ms=latency_ms,
        )
        metrics.REQUESTS.labels("none", "failed").inc()
        metrics.LATENCY.labels("none").observe(latency_ms / 1000)
        if isinstance(e, ProviderError) and e.status in (400, 422):
            raise HTTPException(e.status, "Upstream rejected the request")
        raise HTTPException(502, "All providers failed")

    # 4. Cost + logging
    latency_ms = int((time.perf_counter() - started) * 1000)
    provider = result["provider"]
    in_price, out_price = st.settings.model_prices.get(
        f"{provider}/{result['model']}", prices[provider]
    )
    cost = (
        result["prompt_tokens"] * in_price + result["completion_tokens"] * out_price
    ) / 1_000_000

    await st.repo.log_usage(
        reservation_id=reservation,
        team_id=auth["team_id"],
        api_key_id=auth["key_id"],
        provider=provider,
        model=result["model"],
        status="ok",
        prompt_tokens=result["prompt_tokens"],
        completion_tokens=result["completion_tokens"],
        cost_usd=cost,
        latency_ms=latency_ms,
        fallback_used=result["fallback_used"],
        fallback_reason=result.get("fallback_reason"),
    )

    metrics.REQUESTS.labels(provider, "ok").inc()
    metrics.LATENCY.labels(provider).observe(latency_ms / 1000)
    metrics.TOKENS.labels(provider, "prompt").inc(result["prompt_tokens"])
    metrics.TOKENS.labels(provider, "completion").inc(result["completion_tokens"])
    metrics.COST.labels(provider).inc(cost)
    if result["fallback_used"]:
        metrics.FALLBACKS.labels(provider).inc()

    # 5. OpenAI-compatible response
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex[:24]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": result["model"],
        "choices": [
            {
                "index": 0,
                "finish_reason": result.get("finish_reason", "stop"),
                "message": {"role": "assistant", "content": result["text"]},
            }
        ],
        "usage": {
            "prompt_tokens": result["prompt_tokens"],
            "completion_tokens": result["completion_tokens"],
            "total_tokens": result["prompt_tokens"] + result["completion_tokens"],
        },
        "gateway": {
            "provider": provider,
            "fallback_used": result["fallback_used"],
            "attempts": result["attempts"],
            "latency_ms": latency_ms,
            "cost_usd": round(cost, 8),
        },
    }
