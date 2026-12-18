import json
import time
import uuid

import anyio
from starlette.responses import JSONResponse, Response

from .. import metrics
from ..core.errors import AllProvidersFailed, ProviderError
from ..core.fallback import execute


class InterruptedStream(Exception):
    """The client already received output from this provider."""


class ChatStream(Response):
    media_type = "text/event-stream"

    def __init__(self, state, route, req, auth, prices, reservation, input_allowance):
        super().__init__(headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
        del self.headers["content-length"]
        self.state, self.route, self.req, self.auth = state, route, req, auth
        self.prices, self.reservation, self.input_allowance = prices, reservation, input_allowance

    async def __call__(self, scope, receive, send):
        st = self.state
        started = time.monotonic()
        messages = [m.model_dump() for m in self.req.messages]
        common = {
            "id": "chatcmpl-" + uuid.uuid4().hex[:24],
            "created": int(time.time()),
            "object": "chat.completion.chunk",
        }
        committed = False
        provider = model = None
        prompt = output = None
        received_bytes = 0
        status = "failed"
        finish = "stop"
        reason = None

        def token_counts():
            pt = prompt if prompt is not None else (self.input_allowance if received_bytes else 0)
            ct = (
                output
                if output is not None
                else min(self.req.max_tokens, (received_bytes + 3) // 4)
            )
            return pt, ct

        async def frame(payload):
            nonlocal committed
            if not committed:
                committed = True
                await send(
                    {"type": "http.response.start", "status": 200, "headers": self.raw_headers}
                )
            data = json.dumps(payload) if isinstance(payload, dict) else payload
            await send(
                {
                    "type": "http.response.body",
                    "body": f"data: {data}\n\n".encode(),
                    "more_body": True,
                }
            )

        def chunk(delta, finish_reason=None):
            return {
                **common,
                "model": model,
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
            }

        async def attempt(adapter):
            nonlocal provider, model, prompt, output, received_bytes, finish
            provider, model = adapter.name, adapter.model
            prompt = output = None
            received_bytes = 0
            finish = "stop"
            try:
                async with adapter.stream(
                    messages, self.req.max_tokens, st.settings.request_timeout
                ) as events:
                    async for event in events:
                        model = event.get("model") or model
                        finish = event.get("finish") or finish
                        if event.get("prompt") is not None:
                            prompt = event["prompt"]
                        if event.get("output") is not None:
                            output = event["output"]
                        text = event.get("text")
                        if text:
                            received_bytes += len(text.encode())
                            await frame(
                                chunk(
                                    {"role": "assistant", "content": text}
                                    if not committed
                                    else {"content": text}
                                )
                            )
            except ProviderError as exc:
                if committed:
                    await st.breaker.record_failure(provider)
                    raise InterruptedStream from exc
                raise
            return {"model": model}

        async def watch_disconnect(group):
            nonlocal status
            while True:
                if (await receive())["type"] == "http.disconnect":
                    if status != "ok":
                        status = "cancelled"
                    group.cancel_scope.cancel()
                    return

        try:
            async with anyio.create_task_group() as group:
                group.start_soon(watch_disconnect, group)
                try:
                    result = await execute(
                        self.route,
                        messages,
                        self.req.max_tokens,
                        timeout=st.settings.request_timeout,
                        attempts=st.settings.max_attempts,
                        breaker=st.breaker,
                        invoke=attempt,
                    )
                    reason = result.get("fallback_reason")
                    await frame(chunk({}, finish))
                    if self.req.stream_options and self.req.stream_options.include_usage:
                        pt, ct = token_counts()
                        await frame(
                            {
                                **common,
                                "model": model,
                                "choices": [],
                                "usage": {
                                    "prompt_tokens": pt,
                                    "completion_tokens": ct,
                                    "total_tokens": pt + ct,
                                },
                            }
                        )
                    await frame("[DONE]")
                    status = "ok"
                    await send({"type": "http.response.body", "body": b""})
                except InterruptedStream:
                    await frame(
                        {
                            "error": {
                                "message": "Provider interrupted the stream",
                                "type": "upstream_error",
                            }
                        }
                    )
                    await send({"type": "http.response.body", "body": b""})
                except (AllProvidersFailed, ProviderError) as exc:
                    code = (
                        exc.status
                        if isinstance(exc, ProviderError) and exc.status in (400, 422)
                        else 502
                    )
                    await JSONResponse({"detail": "Upstream request failed"}, status_code=code)(
                        scope, receive, send
                    )
                except OSError:
                    status = "cancelled"
                finally:
                    group.cancel_scope.cancel()
        finally:
            if committed and status != "ok":
                status = "partial"
            # Providers commonly send usage only on the last frame. Estimate unfinished replies.
            pt, ct = token_counts()
            ip, op = st.settings.model_prices.get(
                f"{provider}/{model}", self.prices.get(provider, (0, 0))
            )
            cost = (pt * ip + ct * op) / 1_000_000
            latency_ms = int((time.monotonic() - started) * 1000)
            fallback = bool(provider and provider != self.route[0].name)
            with anyio.CancelScope(shield=True):
                await st.repo.log_usage(
                    reservation_id=self.reservation,
                    team_id=self.auth["team_id"],
                    api_key_id=self.auth["key_id"],
                    provider=provider,
                    model=model,
                    status=status,
                    usage_estimated=(pt > 0 or ct > 0) and (prompt is None or output is None),
                    prompt_tokens=pt,
                    completion_tokens=ct,
                    cost_usd=cost,
                    fallback_used=fallback,
                    fallback_reason=reason,
                    latency_ms=latency_ms,
                )
            label = provider or "none"
            metrics.REQUESTS.labels(label, status).inc()
            metrics.LATENCY.labels(label).observe(latency_ms / 1000)
            metrics.TOKENS.labels(label, "prompt").inc(pt)
            metrics.TOKENS.labels(label, "completion").inc(ct)
            metrics.COST.labels(label).inc(cost)
            if fallback and status == "ok":
                metrics.FALLBACKS.labels(label).inc()
