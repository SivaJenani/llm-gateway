import asyncio
import logging
import random

from ..metrics import provider_attempt
from .errors import AllProvidersFailed, ProviderError

log = logging.getLogger("gateway.fallback")


def backoff(attempt: int, retry_after: float | None) -> float:
    """Honor retry-after if present, else exponential backoff with jitter."""
    if retry_after is not None:
        return retry_after
    return min(8.0, 0.5 * 2 ** min(attempt, 4)) * random.uniform(0.5, 1.5)


async def execute(
    adapters, messages, max_tokens, timeout=30.0, attempts=2, breaker=None, invoke=None
) -> dict:
    """Try each provider in order. Retry only retryable errors, then fall back.

    Client errors (400/422) are raised immediately: they would fail everywhere.
    Never logs prompts or keys.
    """
    last: ProviderError | None = None
    total_attempts = 0

    fallback_reason = None
    for idx, adapter in enumerate(adapters):
        failure_reason = None
        for attempt in range(attempts):
            if breaker and await breaker.is_open(adapter.name):
                failure_reason = f"{adapter.name}:circuit_open"
                log.info("circuit_open", extra={"provider": adapter.name})
                break
            total_attempts += 1
            try:
                with provider_attempt(adapter, attempt + 1, fallback_reason) as span:
                    result = await (
                        invoke(adapter)
                        if invoke
                        else adapter.complete(messages, max_tokens, timeout)
                    )
                    span.set_attribute("model", result["model"])
            except ProviderError as e:
                last = e
                failure_reason = f"{adapter.name}:{e.reason}"
                log.warning(
                    "provider_failed",
                    extra={
                        "provider": adapter.name,
                        "attempt": attempt + 1,
                        "status": e.status,
                        "reason": e.reason,
                    },
                )
                if not e.should_fallback:
                    raise
                if breaker and await breaker.record_failure(adapter.name):
                    break
                if e.retry_after is not None and e.retry_after > 30:
                    break
                if not e.retryable:
                    break  # 401/403/404: don't retry, move to next provider
                if attempt < attempts - 1:
                    await asyncio.sleep(backoff(attempt, e.retry_after))
                continue

            if breaker:
                await breaker.record_success(adapter.name)
            result.update(provider=adapter.name, fallback_used=idx > 0, attempts=total_attempts)
            if idx > 0:
                result["fallback_reason"] = fallback_reason
            log.info(
                "provider_answered",
                extra={
                    "provider": adapter.name,
                    "model": result["model"],
                    "attempt": total_attempts,
                    "fallback_reason": fallback_reason if idx > 0 else None,
                },
            )
            return result

        fallback_reason = failure_reason
        log.warning(
            "provider_exhausted", extra={"provider": adapter.name, "reason": failure_reason}
        )

    raise AllProvidersFailed(str(last) if last else "no healthy providers available")
