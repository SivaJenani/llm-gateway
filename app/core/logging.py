"""Emit only gateway-owned events and metadata. Raw library messages may contain user data."""

import json
import logging
from contextvars import ContextVar
from datetime import datetime, timezone
from uuid import uuid4

from starlette.datastructures import MutableHeaders
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

request_id = ContextVar("request_id", default="startup")
logger = logging.getLogger("gateway.http")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        fields = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "request_id": request_id.get(),
        }
        # External loggers can interpolate URLs, credentials or exceptions.
        if record.name.startswith("gateway.") and record.msg in {
            "request_completed",
            "circuit_open",
            "provider_failed",
            "provider_answered",
            "provider_exhausted",
        }:
            fields["event"] = str(record.msg)
            for key in ("status", "provider", "attempt", "reason", "model", "fallback_reason"):
                if hasattr(record, key):
                    fields[key] = getattr(record, key)
        else:
            fields["event"] = "runtime_log"
            fields["logger"] = record.name
        return json.dumps(fields)


def configure_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(logging.INFO)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        server_logger = logging.getLogger(name)
        server_logger.handlers.clear()
        server_logger.propagate = True
    # The middleware records completion without logging paths or query strings.
    logging.getLogger("uvicorn.access").disabled = True
    logging.getLogger("httpx").setLevel(logging.WARNING)


class RequestLoggingMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        token = request_id.set(uuid4().hex)
        status = 500
        started = False

        async def send_response(message: Message) -> None:
            nonlocal status, started
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)["X-Request-ID"] = request_id.get()
                started = True
            await send(message)

        try:
            await self.app(scope, receive, send_response)
        except Exception:
            if started:
                raise
            await PlainTextResponse("Internal Server Error", status_code=500)(
                scope, receive, send_response
            )
        finally:
            logger.log(
                logging.ERROR if status >= 500 else logging.INFO,
                "request_completed",
                extra={"status": status},
            )
            request_id.reset(token)
