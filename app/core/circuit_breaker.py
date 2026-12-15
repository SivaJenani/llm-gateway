class Breaker:
    """Redis-backed circuit breaker. After `threshold` failures within 60s the
    provider is 'open' (skipped) until the cooldown TTL expires."""

    def __init__(self, redis, threshold: int = 5, cooldown: int = 30):
        self.redis, self.threshold, self.cooldown = redis, threshold, cooldown

    async def is_open(self, name: str) -> bool:
        return bool(await self.redis.exists(f"cb:open:{name}"))

    async def record_failure(self, name: str) -> None:
        key = f"cb:fail:{name}"
        n = await self.redis.incr(key)
        await self.redis.expire(key, 60)
        if n >= self.threshold:
            await self.redis.set(f"cb:open:{name}", "1", ex=self.cooldown)
            await self.redis.delete(key)

    async def record_success(self, name: str) -> None:
        await self.redis.delete(f"cb:fail:{name}")
