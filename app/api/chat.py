import time
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from .. import metrics
from ..core.auth import authenticate
from ..core.errors import AllProvidersFailed, ProviderError
from ..core.fallback import execute
from ..core.rate_limit import check_rate_limit
from ..models import Team, UsageLog

router = APIRouter()


class Message(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    # OpenAI-compatible: extra fields such as "model" are accepted and ignored,
    # because the gateway decides the model.
    model_config = ConfigDict(extra="allow")
    messages: list[Message] = Field(min_length=1)
    max_tokens: int = Field(default=512, ge=1, le=8192)


async def _month_spend(session, team_id: int) -> float:
    now = datetime.now(timezone.utc)
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    q = select(func.coalesce(func.sum(UsageLog.cost_usd), 0.0)).where(
        UsageLog.team_id == team_id, UsageLog.created_at >= start
    )
    return float((await session.execute(q)).scalar_one())


@router.post("/v1/chat/completions")
async def chat(req: ChatRequest, request: Request, auth: dict = Depends(authenticate)):
    st = request.app.state

    # 1. Rate limit
    await check_rate_limit(st.redis, auth["key_id"], auth["rpm_limit"])

    # 2. Budget
    async with st.db.session_factory() as s:
        team = await s.get(Team, auth["team_id"])
        if (
            team.monthly_budget_usd is not None
            and await _month_spend(s, team.id) >= team.monthly_budget_usd
        ):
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
        async with st.db.session_factory() as s:
            s.add(
                UsageLog(
                    team_id=auth["team_id"],
                    api_key_id=auth["key_id"],
                    status="failed",
                    latency_ms=latency_ms,
                )
            )
            await s.commit()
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

    async with st.db.session_factory() as s:
        s.add(
            UsageLog(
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
        )
        await s.commit()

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
                "finish_reason": "stop",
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
