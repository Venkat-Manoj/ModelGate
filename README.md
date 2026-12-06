# ModelGate

[![CI](https://github.com/Venkat-Manoj/ModelGate/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Venkat-Manoj/ModelGate/actions/workflows/ci.yml)

ModelGate is a FastAPI-based AI API Gateway exposing an OpenAI-style chat-completions API with provider routing, bounded retries, per-call timeouts, concurrency-safe circuit breaking, fallback routing, constant-time API-key authentication, per-key rate limiting, Prometheus observability, and SQLite audit metadata logging. It is a local engineering MVP, not a production or cloud deployment.

## Architecture

```text
Client -> FastAPI (request ID middleware, bearer auth, validation, fixed-window rate limit)
       -> ModelGateway (model routing, async timeout, bounded retries, circuit breaker, 1-hop fallback)
       -> MockProvider | OpenAICompatibleProvider
       -> SQLite prompt-hash event metadata + Prometheus /metrics
```

See [ARCHITECTURE.md](ARCHITECTURE.md) for request lifecycle, reliability policy details, privacy boundaries, and single-process scaling limits.

## Major Features

- OpenAI-style `POST /v1/chat/completions`, `GET /v1/models`, and explicit `HTTP 501` rejection for unsupported streaming requests (`stream=true`).
- Deterministic local mock provider (`mock`) and optional OpenAI-compatible async HTTP upstream adapter (`openai/<upstream-model-name>`).
- Per-provider async timeout (`MODEL_GATEWAY_TIMEOUT_SECONDS`), bounded retries (`MODEL_GATEWAY_MAX_RETRIES`) with early termination on non-retryable `4xx` / invalid-schema responses, and a circuit breaker allowing a single concurrent half-open recovery probe.
- Optional one-hop fallback to a distinct configured provider without recursion.
- Constant-time bearer API-key checks (`hmac.compare_digest`) and atomic async fixed-window rate limiting returning `HTTP 429` with `Retry-After`.
- Request correlation IDs (`X-Request-ID`), sanitized JSON logging excluding prompts and secrets, Prometheus metrics (`/metrics`), and health/admin endpoints (`/health/live`, `/health/ready`, `/admin/providers`, `/admin/events`).
- Privacy-conscious SQLite audit log recording metadata and SHA-256 prompt hashes (never raw prompts or completions) with graceful degradation on DB errors.

## Tech Stack

- **API & Validation:** Python 3.11+ (verified on Python 3.13.13), FastAPI, Uvicorn, Pydantic v2
- **HTTP Adapter & Load Tooling:** HTTPX (async)
- **Observability & Persistence:** `prometheus-client`, SQLite (`sqlite3`)
- **Testing & CI:** Pytest, FastAPI `TestClient`, GitHub Actions (`ci.yml`)
- **Container Configuration (unverified runtime):** Docker & Docker Compose (`Dockerfile`, `docker-compose.yml`)

## Windows Installation and Setup

Python 3.11 or later is required (verified locally on Windows 11 with **Python 3.13.13**).

### Windows PowerShell

```powershell
cd path\to\ModelGate
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
Copy-Item .env.example .env
```

Edit `.env` and replace `MODEL_GATEWAY_API_KEYS` with a long random secret. Then start the local server:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --env-file .env
```

Verify locally in a browser or HTTP client:

- Liveness: `http://127.0.0.1:8000/health/live` (process check)
- Readiness: `http://127.0.0.1:8000/health/ready` (requires a provider and available event store)
- Swagger UI & OpenAPI schema: `http://127.0.0.1:8000/docs` and `http://127.0.0.1:8000/openapi.json`

### Linux / macOS

```bash
cd path/to/ModelGate
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
cp .env.example .env
# Set MODEL_GATEWAY_API_KEYS in .env to a long random secret
python -m uvicorn app.main:app --reload --env-file .env
```

## Production configuration

For hosted deployments set `MODEL_GATEWAY_ENV=production` and supply
`MODEL_GATEWAY_API_KEYS` through the host's secret manager. Production startup
rejects missing and known placeholder keys. Never commit `.env`.

## Environment Configuration

All variables can be configured via `.env` (see [.env.example](.env.example); keep `.env` out of version control):

| Variable | Default | Purpose |
|---|---:|---|
| `MODEL_GATEWAY_ENV` | `development` | One of `development`, `test`, or `production`; production rejects missing and known placeholder API keys |
| `MODEL_GATEWAY_API_KEYS` | local dev key in development only | Comma-separated accepted bearer keys; each production key must be at least 32 characters and provided as a host secret |
| `MODEL_GATEWAY_PRIMARY_PROVIDER` | `mock` | Default provider for unprefixed model IDs |
| `MODEL_GATEWAY_FALLBACK_PROVIDER` | empty | Optional distinct fallback adapter name |
| `MODEL_GATEWAY_MAX_RETRIES` | `1` | Retries after initial provider call failure |
| `MODEL_GATEWAY_RETRY_BACKOFF_MS` | `150` | Linear retry backoff multiplier in milliseconds |
| `MODEL_GATEWAY_TIMEOUT_SECONDS` | `20` | Per-provider-call timeout in seconds |
| `MODEL_GATEWAY_RATE_LIMIT_REQUESTS` | `30` | Requests allowed per fixed window and API key |
| `MODEL_GATEWAY_RATE_LIMIT_WINDOW_SECONDS` | `60` | Fixed-window duration in seconds |
| `MODEL_GATEWAY_SQLITE_PATH` | `./data/modelgate.db` | Local SQLite audit event store path |
| `MODEL_GATEWAY_CIRCUIT_FAILURE_THRESHOLD` | `3` | Consecutive failed calls before opening the circuit |
| `MODEL_GATEWAY_CIRCUIT_RECOVERY_SECONDS` | `20` | Cooldown before allowing one half-open probe |
| `OPENAI_COMPAT_BASE_URL` | empty | Optional upstream base URL (including `/v1` if required) |
| `OPENAI_COMPAT_API_KEY` | empty | Optional upstream bearer key; keep out of Git |

No external provider calls are made by the test suite or CI workflow.

## API Examples and Endpoints

PowerShell request against the local mock route:

```powershell
$headers = @{ Authorization = "Bearer your-configured-key" }
$body = @{
  model = "mock"
  messages = @(@{ role = "user"; content = "Explain database indexes." })
  temperature = 0.2
  max_tokens = 256
} | ConvertTo-Json -Depth 5
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/v1/chat/completions" `
  -Headers $headers -ContentType "application/json" -Body $body
```

| Method | Route | Authentication | Use |
|---|---|---|---|
| `GET` | `/health/live` | none | Process liveness |
| `GET` | `/health/ready` | none | Configured provider and event-store availability (no upstream probe) |
| `GET` | `/metrics` | none | Prometheus exposition; restrict at the network layer |
| `GET` | `/v1/models` | bearer key | Advertised model routes |
| `POST` | `/v1/chat/completions` | bearer key | OpenAI-style chat completion (`provider` & `request_id` included) |
| `GET` | `/admin/providers` | bearer key | Configured adapters and circuit breaker snapshots |
| `GET` | `/admin/events?limit=20` | bearer key | Recent SQLite event metadata (`limit` clamped 1–100) |

## Testing Instructions

Run the offline unit test suite and syntax checks (no API keys or external network calls required):

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m compileall -q app tests scripts
```

**Independent Windows verification (Python 3.13.13):**
- `python -m pytest -q`: **33 passed, 0 failed**.
- `.\.venv\Scripts\python.exe -m compileall -q app tests scripts`: passed.
- Local Uvicorn check (stopped manually afterward; not a deployment): `GET /health/live` HTTP `200`, `GET /docs` HTTP `200`, OpenAPI schema loaded successfully.

## Local Mock Load Testing

To run the repeatable local mock-provider benchmark (`scripts/load_test.py`) with a dedicated local key and elevated rate limit (`MODEL_GATEWAY_RATE_LIMIT_REQUESTS=10000`) against a running Uvicorn server:

```powershell
.\.venv\Scripts\python.exe scripts/load_test.py --api-key load-test-key --requests 200 --concurrency 20
```

**Local Windows mock-provider measurements** (Python 3.13.13, Uvicorn loopback, 200 requests per run, SQLite in a temporary directory, no external provider):

| Concurrency | Throughput | Average latency | p50 | p95 | p99 | Errors |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 171.23 req/s | 5.83 ms | 5.56 ms | 8.63 ms | 13.41 ms | 0/200 |
| 5 | 218.41 req/s | 22.36 ms | 21.24 ms | 31.90 ms | 64.14 ms | 0/200 |
| 20 | 211.73 req/s | 90.54 ms | 91.34 ms | 111.77 ms | 114.14 ms | 0/200 |

One local Windows run per concurrency, against loopback Uvicorn using the mock provider and SQLite in a fresh temporary directory. These short runs are descriptive local measurements, not real-provider or production capacity results. To reproduce, run the server with `MODEL_GATEWAY_PRIMARY_PROVIDER=mock`, a temporary SQLite path, and a rate limit above 200, then run `scripts/load_test.py` with `--requests 200` at each concurrency.

## Docker Instructions and Limitations

`Dockerfile` and `docker-compose.yml` define a non-root container (`appuser`), a `/health/live` health check, localhost port binding (`127.0.0.1:8000:8000`), an external `.env` file, and a persistent volume for SQLite:

```powershell
Copy-Item .env.example .env
# Edit .env and set MODEL_GATEWAY_API_KEYS to a long random value.
docker compose up --build
```

**Docker verification limitation:** Docker was not installed or available on `PATH` during verification, so **no Docker image build or container startup test has been executed or verified**.

## Optional Render deployment

`render.yaml` is a Blueprint template for a no-cost hobby deployment. To deploy,
push this branch and create a Render Blueprint from the repository, provide
`MODEL_GATEWAY_API_KEYS` as a secret when prompted, review the service plan, then
start the deployment from the Render dashboard. No service is created by this
repository change. After deployment, verify `/health/live`, `/health/ready`,
`/metrics`, and one authenticated mock completion. Roll back by selecting the
previous successful deploy in Render's dashboard.

The free service sleeps when idle and has an ephemeral filesystem. This template
stores SQLite under `/tmp`, so audit events are disposable across restarts or
deploys. It is a public demonstration configuration, not appropriate for durable
audit retention or production workloads. Render documents free services as
intended for testing and hobby projects, not production
([free service limitations](https://render.com/docs/free)).

## Security Considerations

- Replace the placeholder `MODEL_GATEWAY_API_KEYS` in `.env` before exposing the service; never commit `.env` or real provider keys (`OPENAI_COMPAT_API_KEY`).
- Normal API routes and `/admin/*` endpoints share the same configured `MODEL_GATEWAY_API_KEYS` set (no separate admin RBAC or hashed/rotating key store yet).
- `/metrics`, `/health/live`, and `/health/ready` are unauthenticated; restrict access via reverse proxy / firewall rules in shared environments.
- SQLite stores metadata and a plain SHA-256 `prompt_hash` without raw prompt or completion bodies; unkeyed hashes of low-entropy prompts can still be guessed, so treat audit databases as sensitive metadata.

## Current Known Limitations

- **Single-process state:** Rate limits and circuit breaker states live in process memory; multi-worker or multi-replica deployments require Redis or external coordination.
- **SQLite persistence:** Suitable for local MVP/single-host workloads only, not high-concurrency distributed deployments.
- **Not implemented / not verified:** No live upstream provider integration test run, no Docker runtime verification, no streaming (`HTTP 501`), no cloud/production deployment, and no billing, multi-tenant administration, or distributed OpenTelemetry tracing.

## License

[MIT License](LICENSE)
