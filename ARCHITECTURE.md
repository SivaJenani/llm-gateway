# Gateway architecture

A client sends a bearer-authenticated request to FastAPI. The chat handler reads the hashed key from PostgreSQL, increments a Redis minute counter and checks the team's recorded monthly spend. The router walks the configured provider order, consults Redis circuit state and delegates HTTP calls to a provider adapter. The handler persists usage before returning the completion.

| Location | Responsibility |
| --- | --- |
| app/api | Chat and administrator HTTP contracts |
| app/core | Authentication, limits, provider failures, circuit state and retries |
| app/providers | Translate between the gateway message format and OpenAI, Anthropic or Ollama |
| app/models.py and app/db.py | PostgreSQL tables and async database sessions |
| app/config.py and app/main.py | Environment settings, application assembly and process lifecycle |
| tests | HTTP integration tests with SQLite, fake Redis and deterministic providers, plus routing unit tests |
| docs and docs/adr | Requirements, API contract, engineering workflow and architectural decisions |

PostgreSQL is the durable record of teams, key hashes and usage. Redis holds expiring counters shared by workers. Each gateway process builds its provider list at startup. The Compose override supplies local Ollama with a persistent model volume. The health endpoint reports the configured route. It does not probe provider credentials or inference.

A provider outage can trigger retry or fallback. Database and Redis failures remain gateway dependency failures. PostgreSQL serializes budget reservations by team before provider dispatch. Completed requests settle the reserved amount. Application startup applies versioned Alembic migrations. The repository owns team, key, budget and usage queries.

See the [requirements](docs/SRS.md), [HTTP contract](docs/API.md) and [decision log](docs/adr/README.md).
