# Gateway overhead benchmark

At gateway commit `ffed276`, all 10,000 measured requests completed successfully. Median gateway overhead was 185.05 ms and p95 was 308.71 ms. The N1 target of less than 50 ms at p95 failed.

Run from the repository root:

```powershell
docker compose -f benchmarks/compose.yml run --build --rm run
docker compose -f benchmarks/compose.yml down
```

The runner exits with status 1 when p95 misses the target. It uses an isolated PostgreSQL 16 database, Redis 7, one gateway worker and a local OpenAI-compatible HTTP stub. Ten concurrent clients send a single user message ("Hello") with an output limit of eight tokens. After 100 warmup requests, it measures ASGI ingress through the final response body and subtracts the upstream HTTP interval for each request before calculating percentiles.

Baseline machine: AMD Ryzen 7 7435HS, Docker Desktop with 16 logical CPUs and 7.67 GiB RAM available to the engine, Python 3.12.16.

## Request-path profile and connection reuse

Run `docker compose -f benchmarks/compose.yml run --build --rm -e N1_PROFILE=1 run` for a shorter 1,000-request diagnostic. Before pooling, stage p95s in milliseconds were 86.71 for budget reservation, 78.41 for key lookup, 52.72 for usage settlement, 51.01 for routing policy lookup, 10.22 per Redis command and 8.82 for synchronous HTTP client construction. Stage percentiles include contention and cannot be summed to obtain request p95.

With one HTTP client per provider per gateway lifespan, all 10,000 measured requests succeeded. Median overhead was 129.56 ms and p95 was 224.05 ms. The 50 ms p95 objective remains open. The regression suite ran on the same host during part of this second measurement, so the exact improvement should be confirmed on an idle host.

## Budget reservation timing

With HTTP connection reuse, 10 clients for one team, 100 warmup requests and 1,000 measured requests, p95 was 62.23 ms for the full reservation, 32.96 ms for the team SELECT FOR UPDATE statement, and 5.62 ms for the monthly usage SUM. Statement durations are measured at the SQLAlchemy cursor boundary, including the database round trip. Percentiles are computed independently.

PostgreSQL lock-wait logging in the isolated benchmark container (log_lock_waits on, deadlock_timeout 1 ms) recorded 847 delayed lock acquisitions for the team SELECT across warmup and measurement. Among those logged events the p95 wait was 23.131 ms. This conditional percentile excludes short or uncontended acquisitions. Overall diagnostic overhead was 205.88 ms p95. The next experiment is to shorten the serialized budget reservation and verify concurrent requests still cannot overspend.

## Conditional budget reservation

After locking the team row, one INSERT SELECT checks monthly spend and records the reservation. The PostgreSQL concurrency test admits one of ten simultaneous $0.75 requests with a $1 budget and verifies release on failure, exact-limit admission and rejection once exhausted.

All 10,000 measured completions succeeded on Python 3.12.16. Median overhead was 88.22 ms and p95 was 146.73 ms, above the 50 ms target. The regression suite finished before this run. Host load varied across runs, so the full difference from 224.05 ms cannot be attributed to the query change alone.

A separate 1,000-request profile on a fresh database measured p95 of 41.97 ms for reservation, including a 19.04 ms lock query and 6.06 ms conditional insert (independent percentiles). Key lookup measured 44.03 ms, routing policy lookup 33.30 ms, usage settlement 32.51 ms and Redis commands 4.19 ms.

## Combined key and routing policy lookup

One indexed key lookup now joins the ordered team policy in the same statement. The outer join keeps the default route available for teams without a saved policy. PostgreSQL tests cover tenant isolation, immediate policy replacement and removal, and revocation between requests.

All 10,000 measured requests succeeded with 10 clients and the default route. Median overhead was 75.96 ms and p95 was 111.96 ms, above the 50 ms target. The previous run measured 146.73 ms p95. The difference is an observed comparison across runs. This workload exercises an empty policy, so latency with populated policies remains unmeasured.

A separate 1,000-request diagnostic measured 57.51 ms p95 for the combined repository call, 37.45 ms for budget reservation, 23.80 ms for settlement and 4.95 ms per Redis command. Repository timings include session and connection management.

## PostgreSQL connection reuse

Two 1,000-request profiles on fresh databases compared five and ten retained connections per worker. The total cap was 15 in both runs. After warmup the pool opened 48 physical connections with five retained and zero with ten.

| p95 in ms | Five retained | Ten retained |
| --- | ---: | ---: |
| Key and policy repository call | 29.10 | 17.57 |
| Pool checkout during lookup | 0.40 | 0.02 |
| SQL execution during lookup | 9.02 | 8.25 |
| Session close during lookup | 5.58 | 5.20 |

Each percentile is calculated independently. The checkout distribution includes reused connections, so its p95 can miss infrequent connection creation. The repository call also includes statement construction and result processing.

The full run with ten retained connections and profiling disabled completed 10,000 requests with ten clients. Median overhead was 75.42 ms and p95 was 100.92 ms. N1 still exceeds the 50 ms target. The previous full run measured 111.96 ms p95.

## Rate-limit contention and transaction timing

In 1,000-request diagnostics the WATCH implementation retried 538 times and rate-limit p95 was 22.52 ms. One atomic Redis EVAL checking all four counters measured 4.15 ms with zero retries. PostgreSQL commit and rollback p95s were 5.28 and 5.97 ms before the change and 4.26 and 4.85 ms afterward. Budget reservation still took 33.91 ms at p95, including a 17.42 ms team lock query. These percentiles are independent.

Two fresh 10,000-request runs with the script completed all requests. Median/p95 overhead measured 75.46/122.83 ms and 76.76/115.00 ms. Both p95s exceeded the earlier 100.92 ms result and the 50 ms objective. The isolated Redis improvement has yet to translate to lower overall latency. The script requires Redis EVAL access. Install requirements-dev.txt for Lua support in the fake Redis tests.
