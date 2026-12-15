import asyncio
import math
import time
from abc import ABC, abstractmethod
from email.utils import parsedate_to_datetime

import httpx

from ..core.errors import ProviderError


def retry_after_seconds(value: str | None) -> float | None:
    if not value:
        return None
    try:
        seconds = float(value)
        return seconds if math.isfinite(seconds) and seconds >= 0 else None
    except ValueError:
        try:
            deadline = parsedate_to_datetime(value)
            if deadline.tzinfo is not None:
                return max(0.0, deadline.timestamp() - time.time())
        except (ValueError, TypeError, OverflowError, OSError):
            pass
        return None


class ProviderAdapter(ABC):
    name: str

    @abstractmethod
    async def complete(self, messages: list[dict], max_tokens: int, timeout: float) -> dict:
        """Return {"text", "prompt_tokens", "completion_tokens", "model"}."""

    async def _post(self, url: str, headers: dict, body: dict, timeout: float) -> dict:
        try:
            async with asyncio.timeout(timeout), httpx.AsyncClient(timeout=timeout) as client:
                r = await client.post(url, headers=headers, json=body)
        except (TimeoutError, httpx.TimeoutException) as e:
            raise ProviderError("Provider timed out", reason="timeout") from e
        except (httpx.NetworkError, httpx.RemoteProtocolError, httpx.ProxyError) as e:
            raise ProviderError(f"{self.name} network error: {type(e).__name__}", status=None)
        if r.status_code != 200:
            retry_after = retry_after_seconds(r.headers.get("retry-after"))
            raise ProviderError(f"{self.name} returned {r.status_code}", r.status_code, retry_after)
        try:
            data = r.json()
            if not isinstance(data, dict):
                raise ValueError
            return data
        except ValueError:
            raise ProviderError("Invalid provider JSON", 502) from None
