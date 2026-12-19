"""N1 acceptance benchmark. Run via benchmarks/compose.yml."""

import asyncio
import json
import math
import os
import platform
import subprocess
import sys
import tempfile
import time
from contextvars import ContextVar
from uuid import uuid4

import httpx
from asyncpg.transaction import Transaction
from fastapi import FastAPI, Request
from redis.asyncio.client import Pipeline
from redis.exceptions import WatchError
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import chat
from app.main import create_app
from app.providers.openai_adapter import OpenAIAdapter

PROFILE = os.getenv("N1_PROFILE") == "1"
COUNT = 1000 if PROFILE else 10_000
CLIENTS = 10
PAYLOAD = {"messages": [{"role": "user", "content": "Hello"}], "max_tokens": 8}
stub = FastAPI()


@stub.post("/chat/completions")
async def completion(request: Request):
    body = await request.json()
    return {
        "model": body["model"],
        "choices": [{"message": {"content": "Hi"}}],
        "usage": {"prompt_tokens": 4, "completion_tokens": 1},
    }


def gateway():
    """Install measurement hooks only in the benchmark gateway process."""
    adapter = OpenAIAdapter("stub", "bench", "http://127.0.0.1:8101")
    app = create_app(route=[adapter])
    samples = []
    current = ContextVar("timing", default=None)
    original_send = httpx.AsyncClient.send

    async def timed_send(client, request, **kwargs):
        timing = current.get()
        if timing is not None:
            # Include connection and response-body waits. Client construction and
            # provider JSON parsing remain charged to the gateway.
            async def trace(event, info):
                if event == "http11.receive_response_body.complete":
                    timing["upstream"] += time.perf_counter_ns() - start
                    timing["calls"] += 1

            request.extensions["trace"] = trace
            start = time.perf_counter_ns()
        return await original_send(client, request, **kwargs)

    httpx.AsyncClient.send = timed_send

    stages = {}
    connections = 0
    conflicts = 0
    if PROFILE:

        def observe(name, start):
            if current.get() is not None:
                stages.setdefault(name, []).append((time.perf_counter_ns() - start) / 1e6)

        engine = app.state.db.engine.sync_engine
        lookup = ContextVar("lookup", default=False)
        original_connect = engine.pool.connect

        @event.listens_for(engine, "connect")
        def count_connection(dbapi_connection, connection_record):
            nonlocal connections
            if current.get() is not None:
                connections += 1

        def timed_connect():
            start = time.perf_counter_ns()
            connection = original_connect()
            if lookup.get():
                observe("key_checkout", start)
            return connection

        engine.pool.connect = timed_connect
        original_close = AsyncSession.close

        async def timed_close(session):
            start = time.perf_counter_ns()
            await original_close(session)
            if lookup.get():
                observe("key_close", start)

        AsyncSession.close = timed_close

        @event.listens_for(engine, "before_cursor_execute")
        def before_sql(conn, cursor, statement, parameters, context, executemany):
            if current.get() is not None:
                if lookup.get():
                    context.n1_stage = "key_sql"
                elif "FOR UPDATE" in statement and "teams.monthly_budget_usd" in statement:
                    context.n1_stage = "budget_lock_query"
                elif "sum(usage_logs.cost_usd)" in statement:
                    context.n1_stage = (
                        "conditional_reservation"
                        if statement.startswith("INSERT")
                        else "monthly_usage_sum"
                    )
                if hasattr(context, "n1_stage"):
                    context.n1_start = time.perf_counter_ns()

        @event.listens_for(engine, "after_cursor_execute")
        def after_sql(conn, cursor, statement, parameters, context, executemany):
            if hasattr(context, "n1_stage"):
                observe(context.n1_stage, context.n1_start)

        def instrument(instance, method):
            original = getattr(instance, method)

            async def measured(*args, **kwargs):
                nonlocal conflicts
                start = time.perf_counter_ns()
                token = lookup.set(method == "key_with_policy")
                try:
                    return await original(*args, **kwargs)
                except WatchError:
                    if method == "execute" and current.get() is not None:
                        conflicts += 1
                    raise
                finally:
                    lookup.reset(token)
                    observe(method, start)

            setattr(instance, method, measured)

        for method in ("key_with_policy", "reserve_budget", "log_usage"):
            instrument(app.state.repo, method)
        instrument(app.state.redis, "execute_command")
        instrument(chat, "check_rate_limit")
        instrument(Pipeline, "execute")
        instrument(Transaction, "commit")
        instrument(Transaction, "rollback")
        original_init = httpx.AsyncClient.__init__

        def timed_init(client, *args, **kwargs):
            start = time.perf_counter_ns()
            original_init(client, *args, **kwargs)
            observe("http_client_init", start)

        httpx.AsyncClient.__init__ = timed_init

    @app.get("/profile")
    async def profile():
        timings = {
            name: round(sorted(values)[math.ceil(0.95 * len(values)) - 1], 2)
            for name, values in stages.items()
        }
        return {"p95_ms": timings, "new_connections": connections, "watch_conflicts": conflicts}

    @app.get("/samples")
    async def results():
        return samples

    async def measure(scope, receive, send):
        start = time.perf_counter_ns()
        if scope["type"] != "http" or (b"x-benchmark", b"measure") not in scope["headers"]:
            return await app(scope, receive, send)
        timing = {"calls": 0, "upstream": 0}
        token = current.set(timing)

        async def measured_send(message):
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body"):
                samples.append(
                    (time.perf_counter_ns() - start, timing["upstream"], timing["calls"])
                )

        try:
            await app(scope, receive, measured_send)
        finally:
            current.reset(token)

    return measure


async def run():
    async with httpx.AsyncClient(base_url="http://127.0.0.1:8100", timeout=60) as client:
        for path in ["http://127.0.0.1:8101/openapi.json", "/health"]:
            for _ in range(100):
                try:
                    (await client.get(path)).raise_for_status()
                    break
                except httpx.ConnectError:
                    await asyncio.sleep(0.25)
            else:
                raise RuntimeError(f"Service did not start: {path}")
        admin = {"X-Admin-Token": os.environ["ADMIN_TOKEN"]}
        team = await client.post(
            "/admin/teams", headers=admin, json={"name": uuid4().hex, "monthly_budget_usd": 1000}
        )
        key = await client.post(
            "/admin/keys",
            headers=admin,
            json={
                "team_id": team.raise_for_status().json()["id"],
                "rpm_limit": 20000,
                "tpm_limit": 2000000,
            },
        )
        headers = {"Authorization": "Bearer " + key.raise_for_status().json()["api_key"]}

        async def worker(count, measured):
            for _ in range(count):
                response = await client.post(
                    "/v1/chat/completions",
                    json=PAYLOAD,
                    headers={**headers, "X-Benchmark": "measure" if measured else "warmup"},
                )
                data = response.raise_for_status().json()
                if data["choices"][0]["message"]["content"] != "Hi":
                    raise RuntimeError("Invalid completion")

        await asyncio.gather(*(worker(10, False) for _ in range(CLIENTS)))
        for batch in range(10):
            await asyncio.gather(*(worker(COUNT // CLIENTS // 10, True) for _ in range(CLIENTS)))
            print(f"{(batch + 1) * COUNT // 10}/{COUNT} completed", flush=True)
        if PROFILE:
            print("Database and request profile", (await client.get("/profile")).json())
        samples = (await client.get("/samples")).raise_for_status().json()
        if len(samples) != COUNT or any(c != 1 or not 0 < u <= t for t, u, c in samples):
            raise RuntimeError("Missing or inconsistent per-request timings")
        overhead = sorted((total - upstream) / 1e6 for total, upstream, _ in samples)
        p95 = overhead[math.ceil(0.95 * COUNT) - 1]
        print(
            json.dumps(
                {
                    "requests": COUNT,
                    "clients": CLIENTS,
                    "payload": PAYLOAD,
                    "python": platform.python_version(),
                    "p95_ms": p95,
                    "p50_ms": overhead[COUNT // 2 - 1],
                    "pass": p95 < 50,
                }
            )
        )
        return 0 if p95 < 50 else 1


if __name__ == "__main__":
    processes = []
    with tempfile.TemporaryFile(mode="w+") as logs:
        try:
            for target, port, flags in [("stub", "8101", []), ("gateway", "8100", ["--factory"])]:
                processes.append(
                    subprocess.Popen(
                        [
                            sys.executable,
                            "-m",
                            "uvicorn",
                            f"benchmarks.n1:{target}",
                            "--port",
                            port,
                            *flags,
                        ],
                        stdout=logs,
                        stderr=logs,
                    )
                )
            sys.exit(asyncio.run(run()))
        except Exception:
            logs.seek(max(0, logs.seek(0, 2) - 2000))
            print(logs.read(), file=sys.stderr)
            raise
        finally:
            for process in processes:
                process.terminate()
            for process in processes:
                process.wait()
