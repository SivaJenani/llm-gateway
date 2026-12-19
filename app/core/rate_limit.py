import time

from fastapi import HTTPException

# KEYS and the first four arguments follow key RPM, key TPM, team RPM, team TPM.
# Check every limit before writing so rejected requests consume no allowance.
_RESERVE = """
local increments = {1, tonumber(ARGV[5]), 1, tonumber(ARGV[5])}
for i, key in ipairs(KEYS) do
    local count = tonumber(redis.call('GET', key) or '0')
    if count + increments[i] > tonumber(ARGV[i]) then
        return 0
    end
end
for i, key in ipairs(KEYS) do
    redis.call('INCRBY', key, increments[i])
    redis.call('EXPIREAT', key, ARGV[6])
end
return 1
"""


async def check_rate_limit(redis, auth, settings, tokens: int) -> None:
    """Reserve one request and its token allowance atomically at both scopes."""
    now = int(time.time())
    window = now // 60
    end = (window + 1) * 60
    admitted = await redis.eval(
        _RESERVE,
        4,
        f"rl:{auth['key_id']}:{window}",
        f"tpm:key:{auth['key_id']}:{window}",
        f"rpm:team:{auth['team_id']}:{window}",
        f"tpm:team:{auth['team_id']}:{window}",
        auth["rpm_limit"],
        auth["tpm_limit"],
        settings.team_rpm_limit,
        settings.team_tpm_limit,
        tokens,
        end + 1,
    )
    if not admitted:
        raise HTTPException(429, "Rate limit exceeded", headers={"Retry-After": str(end - now)})
