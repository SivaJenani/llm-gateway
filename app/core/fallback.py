import asyncio
import logging
import random

from .errors import AllProvidersFailed, ProviderError

log = logging.getLogger("gateway.fallback")


def backoff(attempt: int, retry_after: float | None) -> float:
    """Honor retry-after if present, else exponential backoff with jitter."""
    if retry_after:
        return min(retry_after, 30.0)
    return min(8.0, 0.5 * 2**attempt) * random.uniform(0.5, 1.5)


async def execute(adapters, messages, max_tokens, timeout=30.0, attempts=2, breaker=None) -> dict:
    """Try each provider in order. Retry only retryable errors, then fall back.

    Client errors (400/422) are raised immediately: they would fail everywhere.
    Never logs prompts or keys.
    """
    last: ProviderError | None = None
    total_attempts = 0

    for idx, adapter in enumerate(adapters):
        if breaker and await breaker.is_open(adapter.name):
            log.info("circuit_open", extra={"provider": adapter.name})
            continue

        for attempt in range(attempts):
            total_attempts += 1
            try:
                result = await adapter.complete(messages, max_tokens, timeout)
            except ProviderError as e:
                last = e
                if not e.should_fallback:
                    raise  # 400/422: caller's fault
                log.warning(
                    "provider_failed",
                    extra={"provider": adapter.name, "attempt": attempt + 1, "status": e.status},
                )
                if breaker:
                    await breaker.record_failure(adapter.name)
                    if await breaker.is_open(adapter.name):
                        break
                if not e.retryable:
                    break  # 401/403/404: don't retry, move to next provider
                if attempt < attempts - 1:
                    await asyncio.sleep(backoff(attempt, e.retry_after))
                continue

            if breaker:
                await breaker.record_success(adapter.name)
            result.update(provider=adapter.name, fallback_used=idx > 0, attempts=total_attempts)
            if idx > 0 and last is not None:
                result["fallback_reason"] = f"status={last.status}"
            return result

        log.warning("provider_exhausted", extra={"provider": adapter.name})

    raise AllProvidersFailed(str(last) if last else "no healthy providers available")
