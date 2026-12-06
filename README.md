# ModelGate

[![CI](https://github.com/Venkat-Manoj/ModelGate/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Venkat-Manoj/ModelGate/actions/workflows/ci.yml)

ModelGate is a FastAPI-based AI API Gateway exposing an OpenAI-style `/v1/chat/completions` API with model routing, bounded retries, per-call timeouts, circuit breaking, one-hop fallback, constant-time bearer/SHA-256 API-key authentication, rate limiting, Prometheus observability, and SQLite or PostgreSQL + Alembic audit metadata persistence.

It supports both single-node local execution (in-memory rate limit/breaker + SQLite) and multi-worker distributed infrastructure (shared Redis coordination + pooled PostgreSQL persistence). Live cloud deployment and live paid upstream LLM calls are not automatically executed without explicit credentials and approval.

## Architecture

```text
Client -> FastAPI (X-Request-ID, security headers, optional CORS allowlist)
       -> Constant-time Bearer Auth (user/admin RBAC + raw or sha256:<hex> key rotation)
       -> Rate Limiter (FixedWindowRateLimiter OR atomic Redis Lua RedisFixedWindowRateLimiter)
       -> ModelGateway (routing, timeout, bounded retries, CircuitBreaker/RedisCircuitBreaker, 1-hop fallback)
       -> MockProvider | OpenAICompatibleProvider (shared lifespan HTTPX client)
       -> Prometheus /metrics + Audit Store (SQLite EventStore OR SQLAlchemy PostgreSQL + Alembic)
```

See [ARCHITECTURE.md](ARCHITECTURE.md) for detailed request lifecycle, distributed Redis Lua coordination, PostgreSQL migration workflow, and security guarantees.

## Major Features

- **OpenAI-Compatible Gateway API:** `POST /v1/chat/completions`, `GET /v1/models`, and explicit `HTTP 501` for unsupported streaming (`stream=true`).
- **Hardened Upstream Adapter:** `MockProvider` (`mock`) and `OpenAICompatibleProvider` (`openai/<model>`) with shared HTTPX connection pooling, error classification (`401`/`403`/`400`/`404`/`422` & malformed schemas fail fast; `408`/`425`/`429`/`5xx` and timeouts retry cleanly), `Retry-After` awareness, and fallback token estimation when upstream omits usage.
- **Distributed Multi-Worker State (Optional Redis + PostgreSQL):**
  - Atomic Redis fixed-window rate limiter (`RedisFixedWindowRateLimiter`) storing only hashed key digests, with configurable `fail_open` vs `fail_closed` (`503`) policy.
  - Distributed Redis circuit breaker (`RedisCircuitBreaker`) with leased half-open recovery probes (`probe_until`) to prevent deadlocked probes if a worker crashes.
  - Pooled SQLAlchemy 2.0 audit store (`SQLAlchemyEventStore`) + `alembic` migrations (`alembic/versions/0001_create_request_events.py`) supporting PostgreSQL (`psycopg` v3) and SQLite.
- **Production Security & Observability:**
  - Separate optional admin keys (`MODEL_GATEWAY_ADMIN_API_KEYS`), comma-separated multi-key rotation, `sha256:<hex>` hashed keys, optional bearer protection for `/metrics` (`MODEL_GATEWAY_METRICS_TOKEN`), strict CORS allowlist (`MODEL_GATEWAY_CORS_ORIGINS`), and response hardening headers (`nosniff`, `no-store`, `no-referrer`).
  - Prometheus metrics covering requests, latency histograms, provider attempts/latencies, retries (`modelgate_provider_retries_total`), fallbacks (`modelgate_fallback_calls_total`), rate-limit rejections (`modelgate_rate_limit_rejections_total`), and circuit state (`modelgate_circuit_open`).

## Tech Stack

- **API & Validation:** Python 3.11+ (verified on Python 3.13.13 and CI 3.11/3.13), FastAPI, Uvicorn, Pydantic v2
- **HTTP Client:** HTTPX (async, shared lifespan pool)
- **Distributed State & Persistence:** `redis` (asyncio + Lua), SQLAlchemy 2.0, Alembic, `psycopg[binary]` (PostgreSQL), SQLite (`sqlite3`)
- **Observability & Testing:** `prometheus-client`, Pytest, FastAPI `TestClient`
- **Containers & CI:** Docker, Docker Compose (PostgreSQL 16 + Redis 7 + 2 Uvicorn workers), GitHub Actions (`offline-tests`, `infra-integration`, `docker-verify`)

## Installation and Local Setup

### Windows PowerShell (Single-Node SQLite Mode)

```powershell
cd path\to\ModelGate
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
Copy-Item .env.example .env
# Edit .env and set MODEL_GATEWAY_API_KEYS
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --env-file .env
```

> **Windows Note:** On Windows environments with strict Application Control policies blocking third-party unsigned `.pyd` extensions in global Conda (`SQLAlchemy 2.1.x` `_collections_cy`), create a local `.venv` and install pure-Python SQLAlchemy 2.0 (`.\.venv\Scripts\python.exe -m pip install --no-binary sqlalchemy -r requirements-dev.txt`).

### Docker Compose (Multi-Worker + PostgreSQL 16 + Redis 7)

`docker-compose.yml` provisions `postgres:16-alpine` (with healthcheck), `redis:7-alpine` (with healthcheck), runs `alembic upgrade head`, and starts `modelgate` as non-root `appuser` (`uid 10001`) with `UVICORN_WORKERS=2`:

```bash
cp .env.example .env
# Edit secrets in .env (for production, set >=32-char random keys)
docker compose up --build
```

For standalone single-container SQLite mode without Postgres/Redis:

```bash
docker build -t modelgate:local .
docker run --rm -p 127.0.0.1:8000:8000 \
  -e MODEL_GATEWAY_ENV=production \
  -e MODEL_GATEWAY_API_KEYS=replace-with-32-plus-char-random-secret \
  modelgate:local
```

## Environment Configuration

See [.env.example](.env.example) for the full list of variables:

| Variable | Default | Purpose |
|---|---|---|
| `MODEL_GATEWAY_ENV` | `development` | `development`, `test`, or `production` (enforces non-placeholder keys `>=32` chars & forbids CORS `*`) |
| `MODEL_GATEWAY_API_KEYS` | dev key in `development` | Comma-separated raw keys or `sha256:<hex>` digests |
| `MODEL_GATEWAY_ADMIN_API_KEYS` | empty | Optional dedicated keys required for `/admin/*` (user keys receive `403` when set) |
| `MODEL_GATEWAY_METRICS_TOKEN` | empty | Optional bearer token restricting `GET /metrics` |
| `MODEL_GATEWAY_CORS_ORIGINS` | empty | Comma-separated CORS origin allowlist |
| `MODEL_GATEWAY_PRIMARY_PROVIDER` | `mock` | Default provider for unprefixed model IDs |
| `MODEL_GATEWAY_FALLBACK_PROVIDER` | empty | Optional distinct fallback provider |
| `MODEL_GATEWAY_MAX_RETRIES` | `1` | Retries after initial provider failure |
| `MODEL_GATEWAY_RETRY_BACKOFF_MS` | `150` | Linear retry backoff base (ms) |
| `MODEL_GATEWAY_TIMEOUT_SECONDS` | `20` | Async timeout per provider attempt |
| `MODEL_GATEWAY_RATE_LIMIT_REQUESTS` | `30` | Max requests per fixed window and key |
| `MODEL_GATEWAY_RATE_LIMIT_WINDOW_SECONDS` | `60` | Fixed window duration in seconds |
| `MODEL_GATEWAY_SQLITE_PATH` | `./data/modelgate.db` | SQLite path when `MODEL_GATEWAY_DATABASE_URL` is unset |
| `MODEL_GATEWAY_DATABASE_URL` | empty | PostgreSQL (`postgresql://` / `postgres://`) or SQLite SQLAlchemy URL (`DATABASE_URL` also accepted) |
| `MODEL_GATEWAY_DB_POOL_SIZE` | `5` | SQLAlchemy connection pool size (PostgreSQL) |
| `MODEL_GATEWAY_DB_MAX_OVERFLOW` | `10` | SQLAlchemy pool max overflow (PostgreSQL) |
| `MODEL_GATEWAY_DB_AUTO_CREATE` | `true` (dev/SQLite), `false` (prod Postgres) | Auto-create schema at startup; keep `false` with Alembic in production |
| `MODEL_GATEWAY_REDIS_URL` | empty | Redis URL (`REDIS_URL` also accepted) enabling distributed limiter & circuit breaker |
| `MODEL_GATEWAY_REDIS_FAIL_OPEN` | `true` | Allow traffic (`true`) or return `503` (`false`) if Redis errors |
| `OPENAI_COMPAT_BASE_URL` | empty | Optional upstream base URL (`https://.../v1`) |
| `OPENAI_COMPAT_API_KEY` | empty | Optional upstream bearer key; never commit |

## Endpoints

| Method | Route | Auth | Description |
|---|---|---|---|
| `GET` | `/health/live` | none | Process liveness |
| `GET` | `/health/ready` | none | Provider registry, DB (`SELECT 1`), and Redis (`PING`, when configured) readiness |
| `GET` | `/metrics` | optional (`MODEL_GATEWAY_METRICS_TOKEN`) | Prometheus exposition |
| `GET` | `/v1/models` | user or admin key | Advertised model routes |
| `POST` | `/v1/chat/completions` | user or admin key | OpenAI-style chat completion |
| `GET` | `/admin/providers` | admin key (or user key if admin unset) | Configured adapters and circuit snapshots |
| `GET` | `/admin/events?limit=20` | admin key (or user key if admin unset) | Recent prompt-hashed audit metadata |

## Verification & Test Categories

Tests are explicitly separated into:

1. **Offline Unit & Integration (`-m "not live_provider and not infra"`):**
   - Gateway routing, timeouts, retries, circuit breaking, fallback, schemas, SQLite `:memory:`/`file`, SQLAlchemy + `alembic upgrade head` on SQLite, distributed Redis Lua rate-limit/circuit behavior using protocol fakes, `OpenAICompatibleProvider` HTTPX transport mocks, RBAC/hashed keys/CORS/metrics.
   - Local Windows 11 (`.venv`, Python 3.13.13): **57 passed, 2 skipped** (`test_infra_live.py` & `test_live_provider.py` skipped cleanly when external infra/creds are absent).
2. **Infrastructure Integration (`-m infra`, CI `infra-integration` job):**
   - Runs `alembic upgrade head` against real `postgres:16-alpine` and starts multi-worker `uvicorn --workers 2` connected to real PostgreSQL + `redis:7-alpine`, verifying cross-worker rate limiting and concurrent database writes.
3. **Container Build & Runtime Smoke Test (CI `docker-verify` job):**
   - Validates `docker compose config`, builds `Dockerfile`, runs container as `uid 10001`, verifies `/health/live`, `/health/ready`, `/v1/chat/completions`, and asserts secrets/prompts do not appear in container logs.
4. **Opt-In Live Upstream Provider (`-m live_provider`, skipped by default):**
   - Set `RUN_LIVE_PROVIDER_TESTS=1`, `OPENAI_COMPAT_BASE_URL`, `OPENAI_COMPAT_API_KEY`, and optionally `OPENAI_COMPAT_TEST_MODEL` locally to test against a live endpoint.

## Optional Render Blueprint

`render.yaml` defines a Blueprint with a multi-worker web service (`alembic upgrade head` pre-deploy command + `/health/ready`), managed PostgreSQL, and managed Key Value (Redis). Managed PostgreSQL / paid instance tiers may incur provider charges and are **not** automatically provisioned or deployed by this repository.

## License

[MIT License](LICENSE)
