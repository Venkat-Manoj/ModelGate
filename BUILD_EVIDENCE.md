# ModelGate Verification Evidence

**Scope:** Verified across offline unit/integration suites (Windows 11 + GitHub Actions Python 3.11/3.13), GitHub Actions Linux `ubuntu-latest` service-container integration (`postgres:16-alpine`, `redis:7-alpine`, Uvicorn `--workers 2`), and GitHub Actions Docker container build/smoke verification. **No live paid external LLM provider call or live cloud hosting deployment was performed.**

## Automated Checks

### 1. Local Windows 11 Verification (`.venv`, Python 3.13.13)
- `.\.venv\Scripts\python.exe -m pytest -v -m "not live_provider and not infra"`: **57 passed, 2 deselected** (`tests/test_infra_live.py` and `tests/test_live_provider.py` skipped cleanly when run without external infrastructure/credentials).
- Covers request validation, constant-time raw & `sha256:<hex>` bearer auth, admin vs user key RBAC, `/metrics` bearer protection, strict CORS allowlist, OpenAI-compatible HTTPX error matrix (`401`/`403`/`400`/`404`/`422`/`429`/`503`/timeout/malformed JSON), in-process and Redis-protocol-fake distributed rate limiting/circuit breaking, SQLite `:memory:`/file store, SQLAlchemy 2.0 store, and `alembic upgrade head` on SQLite.
- Local Windows caveats:
  - Docker Desktop, local PostgreSQL, and local Redis daemons are not installed on this Windows machine.
  - Global `miniconda3` had an OS Application Control policy blocking `SQLAlchemy 2.1.10`'s `_collections_cy` Cython extension, so local SQLAlchemy/Alembic checks ran cleanly inside `.venv` with pure-Python `sqlalchemy 2.0.59`.

### 2. GitHub Actions CI ([Run #47625799023](https://github.com/Venkat-Manoj/ModelGate/actions/runs/47625799023) on `feat/production-architecture`, commit `cb46f12ae0c3fa2a2d4d28f2c70022d07d14d5c0`)
- **`offline-tests` (Python 3.11 & 3.13):** Passed (`compileall`, secret/DB tracking scan, and `pytest -v -m "not live_provider and not infra"`).
- **`infra-integration` (`ubuntu-latest` + `postgres:16-alpine` + `redis:7-alpine`):** Passed — executed `python -m alembic upgrade head` against PostgreSQL 16 and ran `tests/test_infra_live.py` spawning a real two-worker `uvicorn --workers 2` process verifying cross-worker Redis fixed-window limits, admin RBAC separation, `/health/ready`, and hashed prompt writes into PostgreSQL.
- **`docker-verify` (`ubuntu-latest`):** Passed — validated `docker compose config -q`, built `Dockerfile`, started non-root container (`uid 10001`), verified `/health/live`, `/health/ready`, and authenticated `POST /v1/chat/completions`, and confirmed container logs contained neither bearer keys nor request prompt content.

## Local Mock-Path Load Observation (Historical Baseline from Codex MVP)

One run at each concurrency against loopback Uvicorn on Windows, using the mock provider and SQLite in a fresh temporary directory (`b5e9b1e` / `3836211` baseline, 200 requests per run):

| Concurrency | Throughput | Mean | p50 | p95 | p99 | Errors |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 171.23 req/s | 5.83 ms | 5.56 ms | 8.63 ms | 13.41 ms | 0/200 |
| 5 | 218.41 req/s | 22.36 ms | 21.24 ms | 31.90 ms | 64.14 ms | 0/200 |
| 20 | 211.73 req/s | 90.54 ms | 91.34 ms | 111.77 ms | 114.14 ms | 0/200 |

These remain single-run local mock-provider measurements, not upstream LLM performance or production capacity guarantees.

## Explicit Limitations & Blocked Items

- **Live external LLM provider call:** Opt-in test (`tests/test_live_provider.py`, `-m live_provider`) is implemented and skipped unless `RUN_LIVE_PROVIDER_TESTS=1`, `OPENAI_COMPAT_BASE_URL`, and `OPENAI_COMPAT_API_KEY` are supplied.
- **Live cloud deployment:** `render.yaml` and Compose production topologies are defined, but no live cloud deployment was executed (requires user billing/account approval).
- **Local Windows container/daemon execution:** Container and Redis/PostgreSQL daemon verification ran in GitHub Actions Linux runners rather than locally on Windows.

## Live Groq Provider Verification — December 6, 2026

- Direct Groq API authentication and model listing: HTTP 200.
- GPT-OSS 20B chat completion: HTTP 200.
- ModelGate live provider integration test: 1 passed.
- Offline regression suite: 57 passed.
- GitHub Actions on commit 1de4787: all 4 jobs passed.
- API credentials were supplied through local environment variables and were not committed.