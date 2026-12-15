RETRYABLE_STATUSES = {429, 500, 502, 503, 504, 529}
# Our credentials/config for that provider are wrong. Retrying is pointless,
# but another provider may still work, so we fall back without retrying.
FALLBACK_ONLY_STATUSES = {401, 403, 404}


class ProviderError(Exception):
    """Error from an upstream provider. status=None means network error/timeout."""

    def __init__(
        self,
        message: str,
        status: int | None = None,
        retry_after: float | None = None,
        *,
        reason: str | None = None,
    ):
        super().__init__(message)
        self.reason = reason or (f"http_{status}" if status is not None else "network_error")
        self.status = status
        self.retry_after = retry_after

    @property
    def retryable(self) -> bool:
        return self.status is None or self.status in RETRYABLE_STATUSES

    @property
    def should_fallback(self) -> bool:
        return self.retryable or self.status in FALLBACK_ONLY_STATUSES


class AllProvidersFailed(Exception):
    pass
