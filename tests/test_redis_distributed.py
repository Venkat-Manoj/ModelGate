from __future__ import annotations

import asyncio
from dataclasses import replace
import time

from fastapi.testclient import TestClient

from app.config import Settings
from app.gateway import RedisCircuitBreaker
from app.main import create_app
from app.providers.mock import MockProvider
from app.rate_limit import RedisFixedWindowRateLimiter


class FakeAsyncRedis:
    """In-process async Redis test double supporting the exact Lua transitions used by ModelGate."""

    def __init__(self, *, healthy: bool = True):
        self.healthy = healthy
        self.counters: dict[str, int] = {}
        self.expiries: dict[str, float] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.lock = asyncio.Lock()

    def _check_health(self) -> None:
        if not self.healthy:
            raise TimeoutError("simulated Redis connection failure")

    async def ping(self) -> bool:
        self._check_health()
        return True

    async def hgetall(self, key: str) -> dict[str, str]:
        self._check_health()
        async with self.lock:
            return dict(self.hashes.get(key, {}))

    async def eval(self, script: str, numkeys: int, *keys_and_args):
        self._check_health()
        assert numkeys == 1
        key = keys_and_args[0]
        args = keys_and_args[1:]
        async with self.lock:
            if "ratelimit" in key:
                ttl_seconds = int(args[0])
                limit = int(args[1])
                retry_after = int(args[2])
                current = self.counters.get(key, 0) + 1
                self.counters[key] = current
                if current == 1:
                    self.expiries[key] = time.time() + ttl_seconds
                if current > limit:
                    return [0, retry_after]
                return [1, 0]

            if "opened_at" in script and "probe_until" in script and "INCR" not in script and "HINCRBY" not in script:
                now = float(args[0])
                recovery = float(args[1])
                probe_ttl = float(args[2])
                state = self.hashes.setdefault(key, {})
                opened_at = state.get("opened_at")
                if not opened_at:
                    return 1
                if now - float(opened_at) < recovery:
                    return 0
                probe_until = state.get("probe_until")
                if probe_until and float(probe_until) > now:
                    return 0
                state["probe_until"] = f"{now + probe_ttl:.6f}"
                return 1

            if "HINCRBY" in script:
                now = float(args[0])
                threshold = int(args[1])
                state = self.hashes.setdefault(key, {})
                failures = int(state.get("failures", "0")) + 1
                state["failures"] = str(failures)
                if state.get("probe_until") or failures >= threshold:
                    state["opened_at"] = f"{now:.6f}"
                    state.pop("probe_until", None)
                return failures

            if 'redis.call("DEL"' in script:
                self.hashes.pop(key, None)
                return 1

            raise AssertionError("Unexpected Lua script")

    async def aclose(self) -> None:
        return None


def _settings(tmp_path, *, redis_fail_open: bool = True) -> Settings:
    return Settings(
        api_keys=("worker-secret-token",),
        primary_provider="mock",
        fallback_provider=None,
        max_retries=0,
        retry_backoff_ms=0,
        rate_limit_requests=3,
        rate_limit_window_seconds=60,
        sqlite_path=str(tmp_path / "events.db"),
        timeout_seconds=2.0,
        openai_base_url=None,
        openai_api_key=None,
        circuit_failure_threshold=2,
        circuit_recovery_seconds=1,
        redis_url="redis://fake.invalid:6379/0",
        redis_fail_open=redis_fail_open,
    )


def test_redis_rate_limiter_hashes_key_and_shares_quota_across_workers(tmp_path):
    redis = FakeAsyncRedis()
    s1 = _settings(tmp_path)
    app1 = create_app(s1, redis_client=redis)
    app2 = create_app(replace(s1, sqlite_path=str(tmp_path / "events2.db")), redis_client=redis)
    headers = {"Authorization": "Bearer worker-secret-token"}

    with TestClient(app1) as c1, TestClient(app2) as c2:
        assert c1.get("/v1/models", headers=headers).status_code == 200
        assert c2.get("/v1/models", headers=headers).status_code == 200
        assert c1.get("/v1/models", headers=headers).status_code == 200
        limited = c2.get("/v1/models", headers=headers)

    assert limited.status_code == 429
    assert int(limited.headers["Retry-After"]) >= 1
    assert all("worker-secret-token" not in k for k in redis.counters)
    assert all(RedisFixedWindowRateLimiter.hash_key("worker-secret-token") in k for k in redis.counters)


def test_redis_circuit_breaker_shares_open_and_single_half_open_probe_across_workers(tmp_path):
    class FailingPrimary:
        name = "flaky"
        fail = True

        async def complete(self, **kwargs):
            if self.fail:
                raise RuntimeError("upstream down")
            return {"id": "ok", "created": 1, "model": "m", "content": "recovered", "prompt_tokens": 1, "completion_tokens": 1}

    redis = FakeAsyncRedis()
    p1 = FailingPrimary()
    p2 = FailingPrimary()
    s = replace(_settings(tmp_path), primary_provider="flaky", rate_limit_requests=100, circuit_recovery_seconds=1)
    app1 = create_app(s, providers={"flaky": p1, "mock": MockProvider()}, redis_client=redis)
    app2 = create_app(replace(s, sqlite_path=str(tmp_path / "e2.db")), providers={"flaky": p2, "mock": MockProvider()}, redis_client=redis)
    headers = {"Authorization": "Bearer worker-secret-token"}
    body = {"model": "flaky-model", "messages": [{"role": "user", "content": "hi"}]}

    with TestClient(app1) as c1, TestClient(app2) as c2:
        assert c1.post("/v1/chat/completions", headers=headers, json=body).status_code == 502
        assert c2.post("/v1/chat/completions", headers=headers, json=body).status_code == 502
        admin = c1.get("/admin/providers", headers=headers).json()
        assert admin["circuits"]["flaky"]["state"] == "open"

    async def probe_race():
        b1 = RedisCircuitBreaker(redis_client=redis, failure_threshold=2, recovery_seconds=1, probe_ttl_seconds=2)
        b2 = RedisCircuitBreaker(redis_client=redis, failure_threshold=2, recovery_seconds=1, probe_ttl_seconds=2)
        await asyncio.sleep(1.05)
        results = await asyncio.gather(*(
            [b1.allow("flaky") for _ in range(8)] + [b2.allow("flaky") for _ in range(8)]
        ))
        assert sum(results) == 1
        await b2.success("flaky")
        assert await b1.snapshot_async(["flaky"]) == {}

    asyncio.run(probe_race())


def test_redis_outage_policies_and_readiness(tmp_path):
    redis = FakeAsyncRedis(healthy=False)
    headers = {"Authorization": "Bearer worker-secret-token"}

    open_app = create_app(_settings(tmp_path, redis_fail_open=True), redis_client=redis)
    with TestClient(open_app) as client:
        ready = client.get("/health/ready")
        assert ready.status_code == 503
        assert ready.json()["detail"]["components"]["redis"] is False
        assert client.get("/v1/models", headers=headers).status_code == 200

    closed_app = create_app(_settings(tmp_path, redis_fail_open=False), redis_client=redis)
    with TestClient(closed_app) as client:
        res = client.get("/v1/models", headers=headers)
        assert res.status_code == 503
