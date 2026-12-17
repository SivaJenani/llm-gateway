# Gateway security review

## Credentials and permissions

Client chat accepts a bearer gateway key. Creation returns the raw value once with Cache-Control: no-store. PostgreSQL retains its SHA-256 digest and display prefix. New keys expire in 90 days by default. Administrators can pass an offset-aware expires_at at issuance and revoke a key by ID. Existing keys retain their previous lifetime after migration. Rotate historical keys, including any copied into a transcript, before public deployment.

The X-Admin-Token header accepts two operator credentials. ADMIN_TOKEN permits reads and mutations. Optional AUDIT_TOKEN permits GET operations on admin reports and metrics. Treat both as cross-team credentials. Generate distinct random secrets outside the repository. PostgreSQL and Redis stay on the internal network. The default gateway port binds to loopback. For public deployments, terminate TLS, configure a request-read timeout at ingress and restrict operator endpoints by network.

## Admission and accounting

Redis admits a chat request only when the key and team have remaining capacity in all four fixed-minute counters. Key creation accepts rpm_limit and tpm_limit. TEAM_RPM_LIMIT and TEAM_TPM_LIMIT apply independently to each team. Admission charges the UTF-8 byte length of message roles and content, a framing allowance and requested max_tokens. This conservative token allowance includes reserved output even when the reply is shorter. Fixed-minute boundaries allow adjacent-window bursts. A denied request returns HTTP 429 with Retry-After in seconds.

MAX_BODY_BYTES defaults to 131072. The gateway counts incoming body chunks before JSON parsing. Chat accepts up to 8192 output tokens. Set DASHBOARD_ORIGIN to a single origin such as https://chat.example.com. Browser JavaScript receives CORS permission only for that origin.

MODEL_PRICES maps provider/model to two rates in USD per million input and output tokens. For example, `{"ollama/qwen2.5:0.5b":[0,0]}` declares a free local model. Configure current contractual prices for hosted models. Existing provider rates supply defaults. Completion accounting uses the returned model override when present.

For a capped team, PostgreSQL locks the team row during admission, includes pending reservations in monthly spend, and reserves the estimated charge at the most expensive eligible rate. A request that cannot fit returns HTTP 402 before dispatch. Success replaces the hold with the charge for reported usage. A handled provider failure releases the hold. If a worker dies during inference, a pending row conservatively holds funds for the billing month. Reconcile those rows with provider records before releasing them. Accounting covers completions returned by the provider. Unreported upstream charges and differences between the admission estimate and provider billing require invoice reconciliation.

## OWASP API Top 10 checklist

This application-level review used the [OWASP 2023 API Security Top 10](https://owasp.org/API-Security/editions/2023/en/0x11-t10/).

| Risk | Review outcome |
| --- | --- |
| API1 Object authorization | Chat derives team and key IDs from authenticated database records. Cross-team queries require an operator credential. |
| API2 Authentication | Checked key hashing, expiry, revocation and separate operator headers. Existing deployments need private operator secrets and rotation of disclosed keys. |
| API3 Property authorization | Chat request fields cannot override the authenticated team, computed charge or route. Key creation returns an explicit response. |
| API4 Resource consumption | Checked body and output ceilings, four atomic quota counters and concurrent budget reservations. Edge connection limits and request deadlines remain deployment controls. |
| API5 Function authorization | Checked auditor reads, rejected auditor mutations, client/admin credential separation and metrics protection. |
| API6 Sensitive flows | Only operators issue credentials and budgets. Chat consumption is limited per team across its keys. |
| API7 Server-side request forgery | Upstream endpoints come from operator configuration. Chat payloads cannot choose an upstream URL. |
| API8 Configuration | Checked exact dashboard origin, loopback binding and rejection of known example admin secrets. Verify TLS and ingress configuration for each deployment. |
| API9 Inventory | Inspected the versioned chat route, admin routes, health, metrics, OpenAPI docs and static dashboard. Record externally exposed routes at deployment. |
| API10 Upstream consumption | Checked provider deadlines, normalized errors and completion schemas. The HTTP reader requests identity encoding and enforces a 2 MiB response ceiling before JSON parsing. Restrict egress to trusted providers. |
