# ModelGate Verification Evidence

**Scope:** Local engineering MVP. Provider tests used the deterministic mock or mocked HTTP clients. No live upstream provider or production deployment was tested.

## Automated checks

- **Local:** Python 3.13.13; `python -m pytest -q` passed (33 tests); `python -m compileall -q app tests scripts` passed.
- **GitHub Actions:** [Run #47614240891](https://github.com/Venkat-Manoj/ModelGate/actions/runs/47614240891) passed on the pull request head for Python 3.11 and 3.13. Both jobs completed dependency installation, compilation, offline tests, and the tracked-secret/database guard.
- Tests cover request validation, authentication, rate limiting, provider routing, timeouts/retries, circuit-breaker recovery, fallback, SQLite event-store behavior, readiness, and metrics.

## Local mock-path load observation

One run at each concurrency against loopback Uvicorn on Windows, using the mock provider and SQLite in a fresh temporary directory. Each run sent 200 requests; all returned without errors.

| Concurrency | Throughput | Mean | p50 | p95 | p99 | Errors |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 171.23 req/s | 5.83 ms | 5.56 ms | 8.63 ms | 13.41 ms | 0/200 |
| 5 | 218.41 req/s | 22.36 ms | 21.24 ms | 31.90 ms | 64.14 ms | 0/200 |
| 20 | 211.73 req/s | 90.54 ms | 91.34 ms | 111.77 ms | 114.14 ms | 0/200 |

These are single-run local mock-provider observations, not real-provider performance, a capacity guarantee, or production evidence. Reproduce with a loopback Uvicorn process configured for the mock provider, a temporary SQLite path, and a request limit above 200, then run `scripts/load_test.py --requests 200` at concurrency 1, 5, and 20.

## Limitations

- Docker was not available on the verification machine; the image and Compose stack were not run.
- No live upstream calls or production deployments were performed.
- The service is a local MVP: rate-limit and circuit-breaker state is per process; shared bearer keys cover admin and user routes; health and metrics routes are unauthenticated; SQLite is single-host storage.
