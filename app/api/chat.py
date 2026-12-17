import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request

from .. import metrics
from ..core.auth import authenticate
from ..core.errors import AllProvidersFailed, ProviderError
from ..core.fallback import execute
from ..core.rate_limit import check_rate_limit
from .schemas import ChatCompletion, ChatRequest

router = APIRouter()


@router.post("/v1/chat/completions", response_model=ChatCompletion)
async def chat(req: ChatRequest, request: Request, auth: dict = Depends(authenticate)):
    st = request.app.state

    # 1. Rate limit
    await check_rate_limit(st.redis, auth["key_id"], auth["rpm_limit"])

    # 2. Budget
    if await st.repo.budget_exhausted(auth["team_id"]):
        raise HTTPException(402, "Monthly budget exhausted")

    # 3. Route with retry + fallback
    messages = [m.model_dump() for m in req.messages]
    started = time.perf_counter()
    try:
        result = await execute(
            st.route,
            messages,
            req.max_tokens,
            timeout=st.settings.request_timeout,
            attempts=st.settings.max_attempts,
            breaker=st.breaker,
        )
    except (ProviderError, AllProvidersFailed) as e:
        latency_ms = int((time.perf_counter() - started) * 1000)
        await st.repo.log_usage(
            team_id=auth["team_id"],
            api_key_id=auth["key_id"],
            status="failed",
            latency_ms=latency_ms,
        )
        metrics.REQUESTS.labels("none", "failed").inc()
        if isinstance(e, ProviderError) and e.status in (400, 422):
            raise HTTPException(e.status, "Upstream rejected the request")
        raise HTTPException(502, "All providers failed")

    # 4. Cost + logging
    latency_ms = int((time.perf_counter() - started) * 1000)
    provider = result["provider"]
    in_price, out_price = st.settings.price(provider)
    cost = (
        result["prompt_tokens"] * in_price + result["completion_tokens"] * out_price
    ) / 1_000_000

    await st.repo.log_usage(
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
