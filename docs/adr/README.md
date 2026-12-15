# Architecture decision records

## ADR 001 · FastAPI for the HTTP gateway

**Accepted.** Provider calls and database operations spend much of their time waiting on I/O. FastAPI supports async request handlers, Pydantic validation, dependency-based authentication and generated OpenAPI docs. Flask was considered, but would require additional integration for this combination. Application lifespan owns connections and tests can inject adapters.

## ADR 002 · Redis for limits and circuit state

**Accepted.** Multiple gateway workers need the same request counts and cooldown state. Redis supplies atomic increments and expiring keys. In-process counters would give each worker a separate allowance. The trade-off is a runtime dependency and transient state on eviction or restart. Fixed minute windows permit bursts across the boundary.

## ADR 003 · OpenAI-compatible chat completions

**Accepted.** Clients can reuse an existing SDK by changing the base URL and key. Adapters normalize different provider formats behind the non-streaming chat contract. A custom request format would require client integration work. Compatibility is scoped to the supported text-chat fields. Provider order and model choice remain operator settings.
