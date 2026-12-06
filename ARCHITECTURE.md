# Architecture Notes

## Request path

```text
Client
  -> FastAPI request ID middleware
  -> bearer-key authentication and in-process fixed-window limiter
  -> Pydantic validation (including aggregate message-content bound)
  -> ModelGateway routing, provider timeout, retry, circuit breaker, fallback
  -> mock or OpenAI-compatible async HTTP adapter
  -> normalized OpenAI-style response
  -> Prometheus metrics and SQLite metadata event
```

The API layer is in `app/main.py`; validated request/response types are in `app/schemas.py`; routing and reliability policy live in `app/gateway.py`; adapters implement the protocol in `app/providers/`; SQLite persistence and Prometheus instrumentation are isolated in `storage.py` and `metrics.py`.

## Reliability behavior

- The gateway applies `MODEL_GATEWAY_TIMEOUT_SECONDS` to every provider call, including injected providers. The HTTP adapter also configures its own HTTPX timeout.
- `MODEL_GATEWAY_MAX_RETRIES` is the number of retries after the initial call. Backoff is linear by attempt. OpenAI-compatible HTTP 408, 425, 429, 5xx, connection errors and timeouts may be retried. Other upstream HTTP errors and malformed response schemas are not retried. Generic provider exceptions are treated as retryable because adapters can use their own exception types.
- A circuit counts one failure per exhausted provider call. Its transitions are protected by an async lock; one request can probe after the recovery interval. Success closes it, and failure reopens it.
- Fallback is attempted once against a distinct configured provider. Fallback calls have their own timeout, retries and breaker state. No fallback recursion occurs.
- SQLite write failures are logged by error type and do not replace the completion response. Event inspection returns 503 if the store cannot be read. An initialization failure leaves the API available with persistence degraded.

## API and privacy

`X-Request-ID` accepts 1–128 ASCII letters, digits, dots, underscores, or hyphens; invalid or missing values are replaced with a generated ID. The ID appears in the response header, completion response and audit event. Application logs are JSON with a small field allowlist and exclude prompts, completions, bearer keys and provider credentials.

The API rejects extra request properties and combined message content above 200,000 characters. Individual messages are bounded to 100,000 characters, there are at most 100 messages, and `stream=true` returns 501. The admin routes currently use the same bearer-key set as normal API routes; this MVP has no separate admin role. `/metrics` and health checks are unauthenticated, so restrict them at the network layer when exposed.

SQLite stores a SHA-256 prompt hash, not raw content. A plain hash of low-entropy text can be guessed, so it is still sensitive metadata. The database is local and single-host. The fixed-window limiter and circuit state are process-local; multiple workers or replicas will have independent limits and breaker state. Use shared Redis coordination and a server database/event pipeline before horizontal scaling.

## Operational endpoints

- `GET /health/live`: process liveness.
- `GET /health/ready`: reports 503 when no provider is configured or the event store is unavailable. It does not make a paid or live upstream probe.
- `GET /metrics`: Prometheus request counts, provider attempt counts, request latency and provider-call latency.
- `GET /admin/providers`: configured adapters and breaker snapshots; requires a bearer API key.
- `GET /admin/events`: recent metadata; `limit` is clamped to 1–100 and requires a bearer API key.

## Resource lifecycle and limits

The HTTPX async client is created and closed with an async context manager for each upstream call. SQLite connections use context managers and a process-local thread lock. There is no application-managed long-lived network client to leak. This keeps ownership simple but adds connection setup cost; a pooled lifespan-managed client is a possible measured optimization.

The mock token count is a character heuristic. OpenAI-compatible token usage is used when available, with the heuristic as a fallback. This project is an MVP: it has no streaming, tenant administration, key rotation, quotas/billing, distributed tracing, distributed coordination, or production deployment evidence.
