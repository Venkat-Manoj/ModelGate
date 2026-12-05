# Build and Verification Record

**Verification date:** 2026-12-05 (Asia/Calcutta)  
**Project:** ModelGate 0.1.0  
**Scope:** Local engineering MVP using the mock provider and FastAPI `TestClient` / local Uvicorn only. No live upstream provider tests, Docker container runs, distributed coordination checks, or production deployments were executed.

## 1. Independent Windows Verification

- **Environment:** Windows 11, **Python 3.13.13** (`.\.venv\Scripts\python.exe`).
- **Command:** `.\.venv\Scripts\python.exe -m pytest -q`
- **Outcome:** **25 passed, 0 failed**, with **2 dependency deprecation warnings** (`opentelemetry._logs` via FastAPI telemetry and `starlette.testclient` `httpx2` warning).
- **Syntax Compilation:** `.\.venv\Scripts\python.exe -m compileall -q app tests scripts` — passed (`exit 0`).
- **Local Uvicorn Runtime Check (manually stopped after verification; not a deployment):**
  - Uvicorn started cleanly.
  - `GET /health/live` returned HTTP `200`.
  - `GET /docs` returned HTTP `200`.
  - OpenAPI schema loaded successfully.
- **Automated Test Coverage (25 offline tests across `tests/test_gateway.py` and `tests/test_hardening.py`):**
  - Auth rejection (`401` missing/invalid key), constant-time comparison, and atomic concurrency rate limiting (`429` with `Retry-After`).
  - Schema bounds (`422` extra fields, empty messages, `>200,000` combined character limit) and `HTTP 501` rejection for `stream=true`.
  - Async timeouts, bounded retries (`HTTP 408/425/429/5xx` vs non-retryable `400`/invalid schema), single concurrent half-open circuit-breaker probe, and one-hop fallback routing.
  - SQLite SHA-256 prompt-hash metadata persistence (`prompt_hash`, no raw prompt/completion text), graceful degradation on SQLite write errors, `X-Request-ID` correlation, Prometheus `/metrics`, health readiness/liveness, and `/admin/*` authorization.

## 2. Codex Execution Environment Measurements

Attributed strictly to Codex's separate build/verification environment (not independently reproduced on Windows):

- **Codex test progression:** Initial collection required installing `requirements-dev.txt` (`prometheus_client` missing initially); unmodified baseline passed **11**, and final suite after hardening passed **25**.
- **Codex local mock load run (`scripts/load_test.py`):** Executed against local Uvicorn (`mock` provider, temporary local key, `10,000` req/min rate limit, local SQLite):

| Measure | Codex Observed Result |
|---|---:|
| Requests / concurrency | 500 / 20 |
| Throughput | 55.77 requests/second |
| Average latency | 349.63 ms |
| p50 latency | 360.95 ms |
| p95 latency | 489.96 ms |
| p99 latency | 520.60 ms |
| Errors | 0 (0%) |

## 3. Release Security & Hygiene Audit

- **Secret & Path Scan:** Scanned all 29 non-ignored files in the repository before commit; **0 real API keys, credentials, private URLs, or machine-specific user paths** found (the only regex match was the literal test placeholder `api_key="never-logged"` in `tests/test_hardening.py`).
- **Git Exclusions Verified:** Confirmed via `git check-ignore` and `git status --ignored --short` that `.env`, `.venv/`, `__pycache__/`, `.pytest_cache/`, and `data/` (containing local `.db` files) are strictly excluded. `.env.example` contains placeholders only.
- **CI Workflow Added:** Added `.github/workflows/ci.yml` running offline on Python `3.11` and `3.13` (`compileall` + `pytest -q` + secret/DB tracking guard) without external API calls or paid credentials.

## 4. Known Verification Gaps & MVP Limits

- **Docker not verified:** `docker` CLI was unavailable; `Dockerfile` and `docker-compose.yml` were inspected only, not built or run.
- **No live upstream provider tests:** `OpenAICompatibleProvider` was verified against mocked HTTPX clients/responses, not a live external API.
- **MVP scope limits:** Plaintext shared bearer keys for API + admin routes, unauthenticated `/metrics` and `/health/*`, single-process memory rate limits/breakers, and local single-host SQLite.
