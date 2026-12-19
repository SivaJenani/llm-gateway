# LLM Gateway with Fallback Routing

One OpenAI-compatible endpoint in front of OpenAI, Anthropic and Ollama.
If the primary provider fails, the gateway retries and then fails over to the
next provider. The calling app never changes its API integration.

## Features
See the [architecture](ARCHITECTURE.md), [requirements](docs/SRS.md), [API contract](docs/API.md) and [development workflow](docs/ENGINEERING.md).

- Unified `POST /v1/chat/completions` (OpenAI-compatible request and response)
- SSE text streaming with fallback before the first emitted token
- Per-team priority, cost, latency or weighted routing
- Timeouts, retries with exponential backoff + jitter, `Retry-After` honored
- Retries only 429/500/502/503/504/529 and network errors; never 400/422
- 401/403/404 from a provider (bad key) skip to the next provider without retrying
- Redis circuit breaker per provider
- Per-key rate limiting (Redis), per-team monthly budgets
- Token, cost and latency tracking (Postgres), Prometheus metrics at `/metrics`
- API keys stored as SHA-256 hashes; prompts and responses are never logged or stored

See the [security controls and OWASP review](docs/SECURITY.md) for roles, limits and deployment settings.

## Quick start
Set a nonempty `ADMIN_TOKEN` and at least one provider pair in `.env` before starting. For OpenAI, set `OPENAI_API_KEY` and `OPENAI_MODEL`. For the bundled local Ollama service, set `OLLAMA_BASE_URL=http://ollama:11434` and `OLLAMA_MODEL` to an installed model. Include the chosen provider in `PROVIDER_ORDER`. Invalid or incomplete provider settings stop startup.

`REQUEST_TIMEOUT` is the deadline in seconds for each upstream HTTP attempt. Retries and fallbacks can extend the duration of a gateway request.

```bash
cp .env.example .env        # fill in your keys, models, ADMIN_TOKEN, prices
docker compose up -d --build
```
Local without Docker: run Postgres and Redis, then
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:create_app --factory --reload
```

## Observability

Set `METRICS_TOKEN` in the ignored `.env` to a dedicated random value, for example the output of `python -c "import secrets; print(secrets.token_urlsafe(32))"`. Start the monitoring overlay from the repository root.

```powershell
docker compose -f docker-compose.yml -f docker-compose.override.yml -f docker-compose.monitor.yml up -d --build
```

Open [Grafana overview](http://localhost:3000/d/gateway-overview/gateway-overview) for provider circuits, firing alerts, chat status codes, errors, routing latency and fallbacks. [Usage and budgets](http://localhost:3000/d/gateway-usage/gateway-usage) shows token rates, cost and team budgets. Both refresh every five seconds. Grafana allows anonymous viewing on localhost. [Prometheus](http://localhost:9090/alerts) evaluates the rules. External notifications require a separate alert receiver.

In [Jaeger](http://localhost:16686), select `llm-gateway` and search for a chat request. Each outbound call has a separate `provider.attempt` span with provider, model, attempt number within the provider and fallback reason. The parent carries the response's `X-Request-ID` as `request_id`. Traces are stored in memory. Outside Compose, enable export with `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` pointing to the OTLP HTTP traces URL.

* `GET /health` checks liveness. `GET /ready` checks Redis and PostgreSQL concurrently with a two-second timeout and returns 503 on failure.
* `GET /metrics` accepts the dedicated bearer token or existing admin/audit authentication. Budget ratios include pending reservations for teams with a positive monthly limit and usage this month.
* Server errors above 5% of chat HTTP responses and fallbacks above 20% of successful completions use two-minute windows. Both require ten seconds above threshold. A circuit open for five seconds triggers ProviderDown. The budget warning fires at 90% for ten seconds. Failed scrapes alert after fifteen seconds.

Run `python scripts/observability_drill.py` with the project dependencies installed. This creates an isolated Compose project, stops a local primary and then its backup, verifies traces and all four alerts through the monitoring APIs, and checks recovery. Watch [the temporary dashboard](http://localhost:13061/d/gateway-overview/gateway-overview) during the drill. The script removes its own containers and volumes on exit.

## Self-service dashboard

Set `SIGNUP_BUDGET_USD=1` in `.env` before starting to enable registration with a $1 monthly budget per new account. Leaving this setting unset disables new registrations. Each signup creates a separate team, so anyone with access to the registration page can create a new budget. Existing teams and demo keys stay separate.

Open [Dashboard](http://localhost:8000/dashboard), create an account and choose **Generate key**. Copy the key when it appears, then open **Chat** and paste it into **Gateway key**. Keys default to 90 days. Edit expiry sets a new lifetime of 1–365 days from now for active keys. Revocation is permanent.

Refresh the dashboard to see this UTC month's requests, tokens and spend. Remaining budget includes pending reservations. Dashboard sessions expire after eight hours.

## Use it
```bash
# 1. create a team with a $10 monthly budget
curl -X POST localhost:8000/admin/teams -H "X-Admin-Token: $ADMIN_TOKEN" \
  -H "Content-Type: application/json" -d '{"name":"demo","monthly_budget_usd":10}'

# 2. create an API key for it (shown once)
curl -X POST localhost:8000/admin/keys -H "X-Admin-Token: $ADMIN_TOKEN" \
  -H "Content-Type: application/json" -d '{"team_id":1,"rpm_limit":30}'

# 3. call the gateway
curl -X POST localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer gw-..." -H "Content-Type: application/json" \
  -d '{"messages":[{"role":"user","content":"Say hi"}]}'
```
The response includes a `gateway` block: provider used, `fallback_used`, attempts, latency, cost.

Works with the OpenAI SDK: set `base_url="http://localhost:8000/v1"` and `api_key="gw-..."`.

## Admin endpoints (header `X-Admin-Token`)
`POST /admin/teams`, `POST /admin/keys`, `DELETE /admin/keys/{id}`,
`GET /admin/usage?team_id=`, `GET /admin/providers` (circuit state).

## Demo the failover
With the local Compose stack running, an Ollama model installed, and an active gateway key,
run `.\scripts\demo-failover.ps1` in PowerShell. The script reads `GATEWAY_API_KEY` or
the saved Windows demo key. It sends one request through a temporary gateway with an
unreachable primary endpoint, prints the backup reply and routing metadata, and removes
the temporary container. Look for `ollama_backup` and `fallback_used=True`.

## Database migrations and sample data

Startup runs Alembic to head. Revision `0001_gateway` creates the original teams, api_keys
and usage_logs tables or adopts a matching existing schema with its data intact.
Revision `0002_catalog` adds providers, models, per-team routing policies and the
usage_logs(team_id, created_at) index. PostgreSQL serializes migrations across workers.

Run `docker compose exec gateway alembic current` to inspect the deployed revision.
Run `docker compose exec gateway python -m app.seed` to seed the demo team and model
catalog. Repeated runs preserve existing rows. Teams without a saved policy use PROVIDER_ORDER. See [streaming and routing](docs/API.md).
The authenticated admin usage endpoint accepts team_id, start (inclusive) and end
(exclusive). Supply timestamps with UTC offsets.

## PostgreSQL integration tests

From the project root in the activated development environment:

```powershell
docker compose --profile test up -d --wait postgres-test redis-test
$env:TEST_REDIS_URL = 'redis://127.0.0.1:56379/0'
$env:TEST_DATABASE_URL = 'postgresql+asyncpg://gateway:gateway@127.0.0.1:55432/gateway_test'
python -m pytest
```

The integration fixture creates a unique schema per test. It exercises upgrades,
legacy data adoption, downgrade to baseline and base, re-upgrade, tenant queries
and seeding. CI provisions a PostgreSQL 16 service for every run. Downgrading to
base deliberately removes the gateway tables in the target schema.

## Tests
```bash
pytest
```
Covers retry rules, fallback order, retry-after, circuit breaker, auth,
rate limiting, budgets, and end-to-end failover with mocked providers.

## Not included yet (next steps)
- React dashboard, Grafana dashboards, OpenTelemetry tracing
- Restrict `/metrics` and `/admin` at your reverse proxy before going public
