import asyncio
import sqlite3
import time
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient

from app.gateway import CircuitBreaker, CircuitState
from app.config import Settings
from app.main import create_app
from app.providers.mock import MockProvider
from app.providers.openai_compatible import OpenAICompatibleProvider, ProviderError
from app.storage import EventStore


@pytest.fixture
def base_settings(tmp_path):
    from app.config import Settings
    return Settings(
        api_keys=("test-secret",), primary_provider="mock", fallback_provider=None,
        max_retries=0, retry_backoff_ms=0, rate_limit_requests=100,
        rate_limit_window_seconds=60, sqlite_path=str(tmp_path / "events.db"),
        timeout_seconds=2.0, openai_base_url=None, openai_api_key=None,
        circuit_failure_threshold=2, circuit_recovery_seconds=5,
    )


def headers():
    return {"Authorization": "Bearer test-secret"}


def payload(text="test"):
    return {"model": "mock", "messages": [{"role": "user", "content": text}]}


def test_invalid_and_oversized_aggregate_request_rejected(base_settings):
    client = TestClient(create_app(base_settings))
    assert client.post("/v1/chat/completions", headers=headers(), json={"messages": []}).status_code == 422
    oversized = {"model": "mock", "messages": [
        {"role": "user", "content": "x" * 100_000},
        {"role": "user", "content": "y" * 100_000},
        {"role": "user", "content": "z"},
    ]}
    assert client.post("/v1/chat/completions", headers=headers(), json=oversized).status_code == 422
    assert client.post("/v1/chat/completions", headers=headers(), json={**payload(), "tools": []}).status_code == 422


def test_rate_limiter_is_atomic_under_concurrent_requests(base_settings):
    settings = replace(base_settings, rate_limit_requests=5)
    client = TestClient(create_app(settings))
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=20) as pool:
        statuses = list(pool.map(lambda _: client.get("/v1/models", headers=headers()).status_code, range(30)))
    assert statuses.count(200) == 5
    assert statuses.count(429) == 25


def test_provider_timeout_is_enforced_by_gateway(base_settings):
    class SlowProvider:
        async def complete(self, **kwargs):
            await asyncio.sleep(0.1)
            return {"content": "late"}

    settings = replace(base_settings, primary_provider="slow", timeout_seconds=0.01, max_retries=0)
    client = TestClient(create_app(settings, providers={"slow": SlowProvider()}))
    response = client.post("/v1/chat/completions", headers=headers(), json={"model": "item", "messages": payload()["messages"]})
    assert response.status_code == 502
    assert "TimeoutError" in response.json()["detail"]


def test_retry_exhaustion_is_bounded(base_settings):
    class BrokenProvider:
        calls = 0
        async def complete(self, **kwargs):
            self.calls += 1
            raise TimeoutError("temporary")

    broken = BrokenProvider()
    settings = replace(base_settings, primary_provider="broken", max_retries=2)
    client = TestClient(create_app(settings, providers={"broken": broken}))
    assert client.post("/v1/chat/completions", headers=headers(), json={"model": "item", "messages": payload()["messages"]}).status_code == 502
    assert broken.calls == 3


def test_half_open_probe_can_recover():
    async def scenario():
        breaker = CircuitBreaker(failure_threshold=1, recovery_seconds=1)
        breaker._states["p"] = CircuitState(failures=1, opened_at=time.monotonic() - 2)
        probes = await asyncio.gather(*(breaker.allow("p") for _ in range(32)))
        assert sum(probes) == 1
        await breaker.success("p")
        assert breaker.snapshot()["p"]["state"] == "closed"
    asyncio.run(scenario())


def test_non_retryable_provider_error_is_not_repeated(base_settings):
    class RejectedProvider:
        calls = 0
        async def complete(self, **kwargs):
            self.calls += 1
            raise ProviderError("Upstream returned HTTP 400", retryable=False)

    provider = RejectedProvider()
    settings = replace(base_settings, primary_provider="rejected", max_retries=4)
    client = TestClient(create_app(settings, providers={"rejected": provider}))
    response = client.post("/v1/chat/completions", headers=headers(), json={"model": "item", "messages": payload()["messages"]})
    assert response.status_code == 502
    assert provider.calls == 1


def test_malformed_provider_usage_is_a_gateway_error_not_server_crash(base_settings):
    class MalformedProvider:
        async def complete(self, **kwargs):
            return {"content": "hello", "prompt_tokens": "not-an-integer"}

    settings = replace(base_settings, primary_provider="malformed", max_retries=2)
    client = TestClient(create_app(settings, providers={"malformed": MalformedProvider()}))
    response = client.post("/v1/chat/completions", headers=headers(), json={"model": "item", "messages": payload()["messages"]})
    assert response.status_code == 502
    assert response.json()["detail"] == "Provider 'malformed' failed: ProviderUnavailable"


def test_sqlite_store_persists_only_prompt_hash(tmp_path):
    store = EventStore(str(tmp_path / "audit.sqlite"))
    store.record(request_id="rid", provider="mock", model="mock", status="success",
                 latency_ms=1.0, prompt="private prompt", prompt_tokens=3, completion_tokens=2)
    row = store.recent()[0]
    assert row["prompt_hash"] == EventStore.hash_prompt("private prompt")
    assert "private prompt" not in str(row)


def test_in_memory_sqlite_store_retains_schema_and_events():
    store = EventStore(":memory:")
    store.record(request_id="rid", provider="mock", model="mock", status="success",
                 latency_ms=1.0, prompt="memory-only prompt")

    rows = store.recent()

    assert len(rows) == 1
    assert rows[0]["prompt_hash"] == EventStore.hash_prompt("memory-only prompt")
    assert "memory-only prompt" not in str(rows[0])


def test_storage_failure_does_not_replace_successful_completion(base_settings, monkeypatch):
    app = create_app(base_settings)
    monkeypatch.setattr(app.state.store, "record", lambda **kwargs: (_ for _ in ()).throw(sqlite3.OperationalError("disk full")))
    response = TestClient(app).post("/v1/chat/completions", headers=headers(), json=payload())
    assert response.status_code == 200


def test_admin_endpoints_require_auth(base_settings):
    client = TestClient(create_app(base_settings))
    assert client.get("/admin/providers").status_code == 401
    assert client.get("/admin/events").status_code == 401


def test_request_correlation_id_and_provider_metrics(base_settings):
    client = TestClient(create_app(base_settings))
    response = client.post("/v1/chat/completions", headers={**headers(), "X-Request-ID": "trace-123"}, json=payload())
    assert response.headers["X-Request-ID"] == "trace-123"
    assert response.json()["request_id"] == "trace-123"
    metrics = client.get("/metrics").text
    assert "modelgate_provider_calls_total{outcome=\"success\",provider=\"mock\"}" in metrics


def test_invalid_upstream_schema_is_not_retried(monkeypatch):
    class FakeResponse:
        is_error = False
        def json(self): return {"choices": []}

    class FakeClient:
        calls = 0
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def post(self, *args, **kwargs):
            type(self).calls += 1
            return FakeResponse()

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    provider = OpenAICompatibleProvider(base_url="https://example.invalid/v1", api_key="never-logged")
    with pytest.raises(ProviderError) as exc:
        asyncio.run(provider.complete(model="x", messages=[], temperature=0, max_tokens=10))
    assert exc.value.retryable is False
    assert FakeClient.calls == 1


def test_empty_provider_registry_is_not_ready(base_settings):
    client = TestClient(create_app(base_settings, providers={}))
    assert client.get("/health/ready").status_code == 503


def test_degraded_event_store_is_not_ready(base_settings):
    app = create_app(base_settings)
    app.state.store.available = False
    response = TestClient(app).get("/health/ready")
    assert response.status_code == 503
    assert response.json()["detail"]["components"] == {
        "providers": True,
        "event_store": False,
    }


def test_model_list_does_not_advertise_unconfigured_mock_provider(base_settings):
    client = TestClient(create_app(base_settings, providers={"custom": object()}))
    response = client.get("/v1/models", headers=headers())
    assert response.status_code == 200
    assert response.json()["data"] == []


def test_production_configuration_requires_explicit_non_placeholder_key(monkeypatch):
    from app.config import Settings

    monkeypatch.setenv("MODEL_GATEWAY_ENV", "production")
    monkeypatch.delenv("MODEL_GATEWAY_API_KEYS", raising=False)
    with pytest.raises(ValueError, match="must contain at least one key"):
        Settings.from_env()

    monkeypatch.setenv("MODEL_GATEWAY_API_KEYS", "replace-with-a-long-random-secret")
    with pytest.raises(ValueError, match="non-placeholder"):
        Settings.from_env()

    monkeypatch.setenv("MODEL_GATEWAY_API_KEYS", "test-production-key-that-is-32-chars-long")
    assert Settings.from_env().environment == "production"


def test_non_finite_timeout_configuration_fails_fast(monkeypatch):
    monkeypatch.setenv("MODEL_GATEWAY_TIMEOUT_SECONDS", "nan")
    with pytest.raises(ValueError, match="finite"):
        Settings.from_env()


@pytest.mark.parametrize(
    ("variable", "value", "message"),
    [
        ("MODEL_GATEWAY_MAX_RETRIES", "many", "must be an integer"),
        ("MODEL_GATEWAY_RATE_LIMIT_REQUESTS", "0", "must be at least 1"),
        ("MODEL_GATEWAY_TIMEOUT_SECONDS", "soon", "must be a number"),
        ("MODEL_GATEWAY_PRIMARY_PROVIDER", "   ", "must not be empty"),
    ],
)
def test_invalid_configuration_fails_fast(monkeypatch, variable, value, message):
    monkeypatch.setenv(variable, value)
    with pytest.raises(ValueError, match=message):
        Settings.from_env()


def test_primary_and_fallback_must_be_distinct(monkeypatch):
    monkeypatch.setenv("MODEL_GATEWAY_PRIMARY_PROVIDER", "mock")
    monkeypatch.setenv("MODEL_GATEWAY_FALLBACK_PROVIDER", "mock")
    with pytest.raises(ValueError, match="must differ"):
        Settings.from_env()
