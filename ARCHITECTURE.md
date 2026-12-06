# Architecture Notes

## Deployment Modes and Request Path

ModelGate supports both **local single-process SQLite mode** and **multi-worker distributed infrastructure mode**:

```text
Client
  -> FastAPI middleware (X-Request-ID correlation, CORS allowlist when configured, security headers)
  -> Bearer auth (constant-time raw or sha256:<hex> key verification; optional separate admin RBAC)
  -> Rate limiter (FixedWindowRateLimiter in-process OR atomic Redis Lua RedisFixedWindowRateLimiter)
  -> Pydantic validation (including message size and non-empty provider-prefixed model validation)
  -> ModelGateway (routing, async timeout, bounded retries w/ Retry-After, circuit breaker, 1-hop fallback)
  -> MockProvider | OpenAICompatibleProvider (shared lifespan HTTPX client when configured in create_app)
  -> Normalized OpenAI-style ChatCompletionResponse
  -> Prometheus /metrics + Audit Event Store (SQLite EventStore OR pooled SQLAlchemy PostgreSQL + Alembic)
```

- `app/main.py`: FastAPI application factory (`create_app`), lifespan management (HTTPX client, Redis pool, DB engine cleanup), auth/RBAC dependencies, middleware, and operational endpoints.
- `app/config.py`: Fail-fast environment validation (`Settings.from_env`).
- `app/schemas.py`: Strict Pydantic v2 request/response contracts (`extra="forbid"` on inputs).
- `app/gateway.py`: `ModelGateway`, in-process `CircuitBreaker`, and distributed `RedisCircuitBreaker`.
- `app/rate_limit.py`: `FixedWindowRateLimiter` and atomic Lua `RedisFixedWindowRateLimiter`.
- `app/providers/`: `MockProvider` and hardened `OpenAICompatibleProvider`.
- `app/storage.py` & `app/db.py`: Legacy single-host `EventStore` (`sqlite3`) and pooled `SQLAlchemyEventStore` (`postgresql+psycopg` / `sqlite`) managed via `alembic/`.
- `app/metrics.py`: Isolated Prometheus `CollectorRegistry` exposing request, provider, retry, fallback, rate-limit rejection, and circuit metrics.

## Reliability & Distributed Coordination

- **Timeouts & Retries:** `MODEL_GATEWAY_TIMEOUT_SECONDS` enforces an `asyncio.wait_for` deadline around every provider call. `OpenAICompatibleProvider` classifies HTTP `401`/`403` (auth), `400`/`404`/`422` (client rejection), and invalid JSON/schemas as **non-retryable**, while `408`/`425`/`429`/`5xx` and transport/timeout errors are **retryable** (respecting numeric `Retry-After` headers capped cleanly on `429`).
- **Distributed Circuit Breaker (`RedisCircuitBreaker`):** When `MODEL_GATEWAY_REDIS_URL` is configured, circuit state is shared in Redis hashes via atomic Lua transitions (`_CIRCUIT_ALLOW_LUA`, `_CIRCUIT_FAILURE_LUA`, `_CIRCUIT_SUCCESS_LUA`). Half-open recovery uses a leased `probe_until` deadline so a crashed worker does not wedge the breaker indefinitely. Transient Redis errors fall back locally and are logged.
- **Distributed Rate Limiting (`RedisFixedWindowRateLimiter`):** Stores only truncated SHA-256 key digests in Redis keys (`<prefix>:ratelimit:<sha256>:<window_start>`). `MODEL_GATEWAY_REDIS_FAIL_OPEN=true` (default) preserves availability on Redis outages; setting `false` fails closed with HTTP `503`.
- **Fallback Routing:** One-hop fallback to a distinct `MODEL_GATEWAY_FALLBACK_PROVIDER`, never recursive, with separate circuit and metrics tracking.

## Persistence & Privacy

- Raw prompts and completions are **never** logged or persisted. Audit rows store `prompt_hash` (SHA-256 hex digest of formatted role/content messages) and token/latency metadata. Unkeyed SHA-256 hashes of low-entropy inputs can still be guessed, so treat audit databases as sensitive metadata.
- When `MODEL_GATEWAY_DATABASE_URL` (or `DATABASE_URL`) is configured, `postgres://` and `postgresql://` URLs are normalized to `postgresql+psycopg://` with connection pooling (`pool_pre_ping=True`). Production multi-worker deployments should run `alembic upgrade head` once before starting workers (`MODEL_GATEWAY_DB_AUTO_CREATE=false`).
- Database write failures are isolated and logged (`event_write_failed`) without failing successful `/v1/chat/completions` responses; `/admin/events` returns HTTP `503` if the store cannot be queried.

## Security & Operational Endpoints

- **Key Separation & Rotation:** Multiple comma-separated keys are supported in `MODEL_GATEWAY_API_KEYS` and `MODEL_GATEWAY_ADMIN_API_KEYS`, using either raw secrets (`>= 32` chars enforced in `production`) or `sha256:<64-hex>` digests. When `MODEL_GATEWAY_ADMIN_API_KEYS` is set, user-only keys receive HTTP `403` on `/admin/providers` and `/admin/events`.
- **Metrics Protection & CORS:** `MODEL_GATEWAY_METRICS_TOKEN` optionally restricts `GET /metrics` to bearer auth. `MODEL_GATEWAY_CORS_ORIGINS` configures an explicit `CORSMiddleware` allowlist (wildcard `*` rejected in `production`). Responses include `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, and `Cache-Control: no-store`.
- **Readiness (`GET /health/ready`):** Checks provider registry presence, live DB connectivity (`SELECT 1`), and Redis `PING` when Redis is configured. Never calls a live external LLM provider.

## Remaining Non-Goals / Limitations

- Streaming (`stream=true`) returns HTTP `501`.
- No multi-tenant UI/billing, dynamic database-backed tenant management, or OpenTelemetry distributed tracing collector export yet.
- Live upstream provider tests (`tests/test_live_provider.py`) and hosted cloud deployments remain opt-in and require explicit credentials/approval.
