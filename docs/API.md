# HTTP contract

Client inference uses the major version in the path. POST /v1/chat/completions accepts a Bearer gateway key. Send messages with string role and content fields and optionally max_tokens (1 through 8192). The configured route selects the model. A successful response has choices, usage, model and a gateway object with provider, attempts, fallback_used, latency_ms and cost_usd.

Additive optional fields can ship within v1. Removing a field, changing its meaning or making an optional input required needs a new major path and a documented migration period. Existing /admin endpoints use X-Admin-Token. The operational /health and /metrics paths remain unversioned.

## Errors

Each HTTP response carries a server-generated `X-Request-ID`. Use it to find the corresponding JSON request-completion and provider retry records. Process lifecycle records use `startup` in the request ID field. Logs omit request bodies, completions, headers and URL query strings.

Handled request errors use a JSON detail field. Most contain a human-readable string. FastAPI input-validation errors contain a list of field error objects. Clients should branch on status and use Retry-After when present.

| HTTP status | Meaning |
| --- | --- |
| 400 or 422 | Upstream rejected the request. Local validation also returns 422 with field details. |
| 401 | Missing, invalid or revoked credential |
| 402 | Recorded team spend has reached its monthly allowance |
| 404 or 409 | Unknown admin resource or duplicate team name |
| 429 | Gateway key exceeded its minute limit. Retry-After is seconds until the next minute. |
| 502 | No provider completed the request |

An unexpected application or infrastructure error can produce HTTP 500. Clients must tolerate a non-JSON body in that case. Provider retry and circuit behavior is internal. The service never returns provider credentials in its error contract.
