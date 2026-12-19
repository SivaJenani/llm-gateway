import asyncio
import json
import math
import time
from abc import ABC, abstractmethod
from contextlib import asynccontextmanager, nullcontext
from email.utils import parsedate_to_datetime

import httpx

from ..core.errors import ProviderError
from .stream_protocol import read_events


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
    protocol: str
    client: httpx.AsyncClient | None = None

    def request_parts(self, messages, max_tokens):
        raise ProviderError("Streaming unsupported by provider", 501)

    name: str

    @abstractmethod
    async def complete(self, messages: list[dict], max_tokens: int, timeout: float) -> dict:
        """Return {"text", "prompt_tokens", "completion_tokens", "model"}."""

    @asynccontextmanager
    async def _response(self, url: str, headers: dict, body: dict, timeout: float):
        try:
            pool = nullcontext(self.client) if self.client is not None else httpx.AsyncClient()
            async with asyncio.timeout(timeout), pool as client:
                async with client.stream(
                    "POST",
                    url,
                    headers={**headers, "Accept-Encoding": "identity"},
                    json=body,
                    timeout=timeout,
                ) as response:
                    if response.status_code != 200:
                        raise ProviderError(
                            f"{self.name} returned {response.status_code}",
                            response.status_code,
                            retry_after_seconds(response.headers.get("retry-after")),
                        )
                    if response.headers.get("content-encoding", "identity").lower() != "identity":
                        raise ProviderError("Unsupported provider response encoding", 502)
                    yield response
        except (TimeoutError, httpx.TimeoutException) as e:
            raise ProviderError("Provider timed out", reason="timeout") from e
        except (httpx.NetworkError, httpx.RemoteProtocolError, httpx.ProxyError) as e:
            raise ProviderError(f"{self.name} network error: {type(e).__name__}", status=None)

    @asynccontextmanager
    async def stream(self, messages, max_tokens, timeout):
        url, headers, body = self.request_parts(messages, max_tokens)
        body["stream"] = True
        if self.protocol == "openai":
            body["stream_options"] = {"include_usage": True}
        async with self._response(url, headers, body, timeout) as response:
            yield read_events(response, self.protocol)

    async def _post(self, url: str, headers: dict, body: dict, timeout: float) -> dict:
        async with self._response(url, headers, body, timeout) as response:
            payload = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=65536):
                if len(payload) + len(chunk) > 2 * 1024 * 1024:
                    raise ProviderError("Provider response too large", 502)
                payload.extend(chunk)
        try:
            data = json.loads(payload)
            if not isinstance(data, dict):
                raise ValueError
            return data
        except ValueError:
            raise ProviderError("Invalid provider JSON", 502) from None
