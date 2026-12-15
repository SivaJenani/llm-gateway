from redis.exceptions import WatchError


class Breaker:
    """Redis-backed circuit breaker. After `threshold` failures within 60s the
    provider is 'open' (skipped) until the cooldown TTL expires."""

    def __init__(self, redis, threshold: int = 5, cooldown: int = 30):
        self.redis, self.threshold, self.cooldown = redis, threshold, cooldown

    async def is_open(self, name: str) -> bool:
        return bool(await self.redis.exists(f"cb:open:{name}"))

    async def record_failure(self, name: str) -> bool:
        """Count failures atomically across workers and return whether the circuit is open."""
        failures = f"cb:fail:{name}"
        opened = f"cb:open:{name}"
        async with self.redis.pipeline() as pipe:
            while True:
                try:
                    await pipe.watch(failures, opened)
                    if await pipe.exists(opened):
                        return True
                    previous = int(await pipe.get(failures) or 0)
                    trip = previous + 1 >= self.threshold
                    pipe.multi()
                    if trip:
                        pipe.set(opened, "1", ex=self.cooldown)
                        pipe.delete(failures)
                    elif previous == 0:
                        pipe.set(failures, 1, ex=60)
                    else:
                        pipe.incr(failures)
                    await pipe.execute()
                    return trip
                except WatchError:
                    continue

    async def record_success(self, name: str) -> None:
        await self.redis.delete(f"cb:fail:{name}")
