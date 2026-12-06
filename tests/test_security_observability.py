from __future__ import annotations

from dataclasses import replace
import hashlib

from fastapi.testclient import TestClient
import pytest

from app.config import Settings
from app.main import create_app
from app.providers.mock import MockProvider


def _settings(tmp_path, **overrides) -> Settings:
    base = Settings(
        api_keys=("user-key-one",),
        primary_provider="mock",
        fallback_provider=None,
        max_retries=1,
        retry_backoff_ms=0,
        rate_limit_requests=20,
        rate_limit_window_seconds=60,
        sqlite_path=str(tmp_path / "sec.db"),
        timeout_seconds=2.0,
        openai_base_url=None,
        openai_api_key=None,
        circuit_failure_threshold=1,
        circuit_recovery_seconds=5,
    )
    return replace(base, **overrides)


def test_admin_key_separation_enforced_when_configured(tmp_path):
    app = create_app(_settings(tmp_path, admin_api_keys=("admin-key-only",)))
    with TestClient(app) as client:
        assert client.get("/v1/models", headers={"Authorization": "Bearer user-key-one"}).status_code == 200
        assert client.get("/admin/providers", headers={"Authorization": "Bearer user-key-one"}).status_code == 403
        assert client.get("/admin/events", headers={"Authorization": "Bearer user-key-one"}).status_code == 403
        assert client.get("/admin/providers", headers={"Authorization": "Bearer admin-key-only"}).status_code == 200
        assert client.get("/admin/events", headers={"Authorization": "Bearer admin-key-only"}).status_code == 200


def test_sha256_hashed_keys_and_key_rotation_supported(tmp_path, monkeypatch):
    old_secret = "old-rotation-key-at-least-32-chars-long"
    new_secret = "new-rotation-key-at-least-32-chars-long"
    hashed_new = "sha256:" + hashlib.sha256(new_secret.encode("utf-8")).hexdigest()
    monkeypatch.setenv("MODEL_GATEWAY_ENV", "production")
    monkeypatch.setenv("MODEL_GATEWAY_API_KEYS", f"{old_secret},{hashed_new}")
    monkeypatch.setenv("MODEL_GATEWAY_SQLITE_PATH", str(tmp_path / "rot.db"))

    app = create_app(Settings.from_env())
    with TestClient(app) as client:
        assert client.get("/v1/models", headers={"Authorization": f"Bearer {old_secret}"}).status_code == 200
        assert client.get("/v1/models", headers={"Authorization": f"Bearer {new_secret}"}).status_code == 200
        assert client.get("/v1/models", headers={"Authorization": f"Bearer {hashed_new}"}).status_code == 401


def test_metrics_bearer_token_and_security_headers(tmp_path):
    app = create_app(
        _settings(
            tmp_path,
            admin_api_keys=("admin-secret",),
            metrics_auth_token="metrics-scrape-secret",
        )
    )
    with TestClient(app) as client:
        unauth = client.get("/metrics")
        assert unauth.status_code == 401
        wrong = client.get("/metrics", headers={"Authorization": "Bearer user-key-one"})
        assert wrong.status_code == 401
        ok = client.get("/metrics", headers={"Authorization": "Bearer metrics-scrape-secret"})
        assert ok.status_code == 200
        assert ok.headers["X-Content-Type-Options"] == "nosniff"
        assert ok.headers["Cache-Control"] == "no-store"


def test_cors_allowlist_and_production_wildcard_rejection(tmp_path, monkeypatch):
    app = create_app(_settings(tmp_path, cors_origins=("https://app.example.com",)))
    with TestClient(app) as client:
        allowed = client.get(
            "/health/live",
            headers={"Origin": "https://app.example.com"},
        )
        blocked = client.get(
            "/health/live",
            headers={"Origin": "https://evil.example.net"},
        )
        assert allowed.headers.get("access-control-allow-origin") == "https://app.example.com"
        assert blocked.headers.get("access-control-allow-origin") is None

    monkeypatch.setenv("MODEL_GATEWAY_ENV", "production")
    monkeypatch.setenv("MODEL_GATEWAY_API_KEYS", "prod-valid-key-that-is-32-chars-minimum")
    monkeypatch.setenv("MODEL_GATEWAY_CORS_ORIGINS", "*")
    with pytest.raises(ValueError, match="Wildcard"):
        Settings.from_env()


def test_expanded_prometheus_metrics_record_retries_fallback_circuit_and_rate_limits(tmp_path):
    class FlakyOnceThenBreak:
        name = "flaky"
        calls = 0

        async def complete(self, **kwargs):
            self.calls += 1
            raise RuntimeError("boom")

    settings = _settings(
        tmp_path,
        primary_provider="flaky",
        fallback_provider="mock",
        max_retries=1,
        rate_limit_requests=2,
        circuit_failure_threshold=1,
    )
    app = create_app(settings, providers={"flaky": FlakyOnceThenBreak(), "mock": MockProvider()})
    headers = {"Authorization": "Bearer user-key-one"}
    with TestClient(app) as client:
        res1 = client.post(
            "/v1/chat/completions",
            headers=headers,
            json={"model": "any", "messages": [{"role": "user", "content": "hi"}]},
        )
        res2 = client.post(
            "/v1/chat/completions",
            headers=headers,
            json={"model": "any", "messages": [{"role": "user", "content": "hi"}]},
        )
        res3 = client.post(
            "/v1/chat/completions",
            headers=headers,
            json={"model": "any", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert res1.status_code == 200
        assert res2.status_code == 200
        assert res3.status_code == 429

        metrics_text = client.get("/metrics").text
        assert 'modelgate_provider_retries_total{provider="flaky"} 1.0' in metrics_text
        assert 'modelgate_fallback_calls_total{from_provider="flaky",to_provider="mock"} 2.0' in metrics_text
        assert 'modelgate_rate_limit_rejections_total{backend="memory"} 1.0' in metrics_text
        assert 'modelgate_circuit_open{provider="flaky"} 1.0' in metrics_text
