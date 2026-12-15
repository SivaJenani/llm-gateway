import time

from fastapi import HTTPException


async def check_rate_limit(redis, key_id: int, rpm_limit: int) -> None:
    """Fixed-window limiter: at most rpm_limit requests per key per minute."""
    now = int(time.time())
    window = now // 60
    key = f"rl:{key_id}:{window}"
    count = await redis.incr(key)
    if count == 1:
        await redis.expire(key, 61)
    if count > rpm_limit:
        retry_after = 60 - (now % 60)
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded",
            headers={"Retry-After": str(retry_after)},
        )
