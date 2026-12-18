# Gateway requirements

The gateway serves teams that want one authenticated chat endpoint and an ordered choice of model providers. Administrators manage credentials, capacity and budgets. The endpoint supports both ordinary and streaming text chat.

| ID | Functional requirement | Acceptance evidence |
| --- | --- | --- |
| F1 | Accept a nonempty list of role/content messages at POST /v1/chat/completions. Return assistant text, model, token usage and gateway routing metadata. | Happy-path and validation API tests |
| F2 | Authenticate gateway keys, reject revoked keys and require an admin token for team, key and usage operations. Return each new raw key once. | Authentication and revocation API tests, key storage inspection |
| F3 | Try configured providers in order. Bound attempts, honor numeric Retry-After up to 30 seconds, skip open circuits and stop on invalid upstream requests. | Fallback and circuit-breaker tests |
| F4 | Limit requests and token allowances per key and team each minute. Reserve projected spend within the UTC monthly budget before dispatch and settle reported usage on completion. | Rate-limit and budget API tests |
| F5 | Record usage, estimated cost, fallback and routing latency. Expose aggregate usage and Prometheus metrics. Keep prompts, completions and raw keys out of usage records and application logs. | Usage assertions, schema and logging review |

## Service objectives

These are acceptance targets. Unit tests alone cannot establish production performance.

| ID | Target | Measurement |
| --- | --- | --- |
| N1 | p95 gateway overhead below 50 ms | Use warm workers, local PostgreSQL and Redis, one healthy instrumented provider stub, 10 concurrent clients and 10,000 valid non-streaming requests. Measure server ingress to response completion with a monotonic clock, subtract time awaiting upstream HTTP per request, then compute p95. Include authentication, accounting and serialization. Record machine specs and payload alongside results. |
| N2 | At least 99.9% successful eligible requests when a provider is healthy | Count successful completions divided by admitted, valid requests over a rolling 30-day window. Independently probe configured providers with the same credentials and deadline. Include gateway failures when any provider could serve the request. Exclude invalid credentials, invalid inputs and quota rejections. Report sample size and unknown provider-health periods separately. Exercise the same ratio in a repeatable primary-outage drill with a healthy fallback. |
| N3 | Every proposed Python change passes the quality gate | CI runs lint, formatting, application type checks and tests on pushes and pull requests. The line-coverage floor is 80%. Tests use isolated data stores and fake provider responses. |

The routing latency histogram starts at provider selection and includes retries and backoff. Measuring N1 requires additional timing at the gateway boundary and around upstream calls. N2 requires independent health observations in the deployment.
