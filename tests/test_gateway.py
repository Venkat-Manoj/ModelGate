from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.providers.mock import MockProvider


@pytest.fixture
def base_settings(tmp_path):
    return Settings(
        api_keys=("test-secret",),
        primary_provider="mock",
        fallback_provider=None,
        max_retries=0,
        retry_backoff_ms=0,
        rate_limit_requests=20,
        rate_limit_window_seconds=60,
        sqlite_path=str(tmp_path / "events.db"),
        timeout_seconds=2.0,
        openai_base_url=None,
        openai_api_key=None,
        circuit_failure_threshold=2,
        circuit_recovery_seconds=5,
    )


@pytest.fixture
def client(base_settings):
    return TestClient(create_app(base_settings))


def auth():
    return {"Authorization": "Bearer test-secret"}


def test_liveness_and_readiness(client):
    assert client.get("/health/live").json() == {"status": "alive"}
    ready = client.get("/health/ready").json()
    assert ready["status"] == "ready"
    assert "mock" in ready["providers"]
    assert ready["components"] == {"providers": True, "event_store": True}


def test_chat_completion_returns_openai_style_response_and_event(client):
    response = client.post(
        "/v1/chat/completions",
        headers=auth(),
        json={"model": "mock", "messages": [{"role": "user", "content": "Explain indexing"}]},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["object"] == "chat.completion"
    assert body["provider"] == "mock"
    assert body["choices"][0]["message"]["role"] == "assistant"
    assert "Explain indexing" in body["choices"][0]["message"]["content"]
    assert body["usage"]["total_tokens"] == (
        body["usage"]["prompt_tokens"] + body["usage"]["completion_tokens"]
    )

    events = client.get("/admin/events", headers=auth()).json()["events"]
    assert len(events) == 1
    assert events[0]["status"] == "success"
    assert events[0]["prompt_hash"]
    assert "Explain indexing" not in str(events[0])


def test_missing_or_invalid_api_key_is_rejected(client):
    missing = client.get("/v1/models")
    invalid = client.get("/v1/models", headers={"Authorization": "Bearer wrong"})
    assert missing.status_code == 401
    assert invalid.status_code == 401


def test_rate_limit_returns_429(tmp_path, base_settings):
    limited_settings = replace(base_settings, rate_limit_requests=1)
    limited_client = TestClient(create_app(limited_settings))
    first = limited_client.get("/v1/models", headers=auth())
    second = limited_client.get("/v1/models", headers=auth())
    assert first.status_code == 200
    assert second.status_code == 429
    assert int(second.headers["Retry-After"]) >= 1


def test_streaming_is_explicitly_rejected(client):
    response = client.post(
        "/v1/chat/completions",
        headers=auth(),
        json={"model": "mock", "stream": True,
              "messages": [{"role": "user", "content": "hello"}]},
    )
    assert response.status_code == 501


def test_fallback_uses_mock_when_primary_provider_fails(base_settings):
    class BrokenProvider:
        name = "broken"

        async def complete(self, **kwargs):
            raise RuntimeError("simulated upstream outage")

    settings = replace(
        base_settings,
        primary_provider="broken",
        fallback_provider="mock",
        circuit_failure_threshold=1,
    )
    app = create_app(settings, providers={"broken": BrokenProvider(), "mock": MockProvider()})
    fallback_client = TestClient(app)
    response = fallback_client.post(
        "/v1/chat/completions",
        headers=auth(),
        json={"model": "production-model", "messages": [{"role": "user", "content": "hello"}]},
    )
    assert response.status_code == 200
    assert response.json()["provider"] == "mock"


def test_provider_failure_without_fallback_returns_502(base_settings):
    class BrokenProvider:
        name = "broken"

        async def complete(self, **kwargs):
            raise RuntimeError("simulated outage")

    settings = replace(base_settings, primary_provider="broken", fallback_provider=None)
    app = create_app(settings, providers={"broken": BrokenProvider()})
    broken_client = TestClient(app)
    response = broken_client.post(
        "/v1/chat/completions",
        headers=auth(),
        json={"model": "production-model", "messages": [{"role": "user", "content": "hello"}]},
    )
    assert response.status_code == 502


def test_metrics_endpoint_exposes_gateway_metrics(client):
    client.post(
        "/v1/chat/completions",
        headers=auth(),
        json={"model": "mock", "messages": [{"role": "user", "content": "metric test"}]},
    )
    response = client.get("/metrics")
    assert response.status_code == 200
    assert "modelgate_requests_total" in response.text
    assert "modelgate_request_latency_seconds" in response.text


def test_primary_provider_is_retried_before_fallback(base_settings):
    class FlakyProvider:
        name = "flaky"

        def __init__(self):
            self.calls = 0

        async def complete(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("transient failure")
            return {
                "id": "recovered",
                "created": 1,
                "model": kwargs["model"],
                "content": "Recovered after retry",
                "prompt_tokens": 3,
                "completion_tokens": 4,
                "finish_reason": "stop",
            }

    flaky = FlakyProvider()
    settings = replace(base_settings, primary_provider="flaky", max_retries=1)
    app = create_app(settings, providers={"flaky": flaky, "mock": MockProvider()})
    retry_client = TestClient(app)
    response = retry_client.post(
        "/v1/chat/completions",
        headers=auth(),
        json={"model": "production-model", "messages": [{"role": "user", "content": "hello"}]},
    )
    assert response.status_code == 200
    assert response.json()["provider"] == "flaky"
    assert flaky.calls == 2


def test_circuit_breaker_opens_after_consecutive_failures(base_settings):
    class BrokenProvider:
        name = "broken"

        async def complete(self, **kwargs):
            raise RuntimeError("offline")

    settings = replace(
        base_settings,
        primary_provider="broken",
        max_retries=0,
        circuit_failure_threshold=2,
    )
    app = create_app(settings, providers={"broken": BrokenProvider()})
    circuit_client = TestClient(app)
    payload = {"model": "production-model", "messages": [{"role": "user", "content": "hello"}]}
    first = circuit_client.post("/v1/chat/completions", headers=auth(), json=payload)
    second = circuit_client.post("/v1/chat/completions", headers=auth(), json=payload)
    status = circuit_client.get("/admin/providers", headers=auth()).json()["circuits"]
    assert first.status_code == 502
    assert second.status_code == 502
    assert status["broken"]["state"] == "open"


def test_circuit_allows_only_one_half_open_recovery_probe():
    import asyncio
    import time
    from app.gateway import CircuitBreaker, CircuitState

    breaker = CircuitBreaker(failure_threshold=1, recovery_seconds=1)
    breaker._states["provider"] = CircuitState(failures=1, opened_at=time.monotonic() - 2)

    first = asyncio.run(breaker.allow("provider"))
    second = asyncio.run(breaker.allow("provider"))
    assert first is True
    assert second is False
    assert breaker.snapshot()["provider"]["state"] == "half_open_probe"

    asyncio.run(breaker.success("provider"))
    assert breaker.snapshot()["provider"]["state"] == "closed"
