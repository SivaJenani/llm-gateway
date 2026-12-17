import time

from fastapi import HTTPException
from redis.exceptions import WatchError


async def check_rate_limit(redis, auth, settings, tokens: int) -> None:
    """Reserve one request and its token allowance atomically at both scopes."""
    async with redis.pipeline() as pipe:
        while True:
            now = int(time.time())
            window = now // 60
            end = (window + 1) * 60
            limits = [
                (f"rl:{auth['key_id']}:{window}", 1, auth["rpm_limit"]),
                (f"tpm:key:{auth['key_id']}:{window}", tokens, auth["tpm_limit"]),
                (f"rpm:team:{auth['team_id']}:{window}", 1, settings.team_rpm_limit),
                (f"tpm:team:{auth['team_id']}:{window}", tokens, settings.team_tpm_limit),
            ]
            keys = [key for key, _, _ in limits]
            try:
                await pipe.watch(*keys)
                counts = await pipe.mget(keys)
                for count, (_, increment, limit) in zip(counts, limits):
                    if int(count or 0) + increment > limit:
                        raise HTTPException(
                            429, "Rate limit exceeded", headers={"Retry-After": str(end - now)}
                        )
                pipe.multi()
                for key, increment, _ in limits:
                    pipe.incrby(key, increment)
                    pipe.expireat(key, end + 1)
                await pipe.execute()
                return
            except WatchError:
                continue
