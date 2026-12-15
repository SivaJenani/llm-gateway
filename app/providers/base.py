import asyncio
from abc import ABC, abstractmethod

import httpx

from ..core.errors import ProviderError


class ProviderAdapter(ABC):
    name: str

    @abstractmethod
    async def complete(self, messages: list[dict], max_tokens: int, timeout: float) -> dict:
        """Return {"text", "prompt_tokens", "completion_tokens", "model"}."""

    async def _post(self, url: str, headers: dict, body: dict, timeout: float) -> dict:
        try:
            async with asyncio.timeout(timeout), httpx.AsyncClient(timeout=timeout) as client:
                r = await client.post(url, headers=headers, json=body)
        except (TimeoutError, httpx.RequestError) as e:
            raise ProviderError(f"{self.name} network error: {type(e).__name__}", status=None)
        if r.status_code != 200:
            ra = r.headers.get("retry-after")
            try:
                retry_after = float(ra) if ra else None
            except ValueError:
                retry_after = None
            raise ProviderError(f"{self.name} returned {r.status_code}", r.status_code, retry_after)
        try:
            data = r.json()
            if not isinstance(data, dict):
                raise ValueError
            return data
        except ValueError:
            raise ProviderError("Invalid provider JSON", 502) from None
