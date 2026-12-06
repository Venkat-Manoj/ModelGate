from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def _live_enabled() -> bool:
    return (
        os.getenv("RUN_LIVE_PROVIDER_TESTS") == "1"
        and bool(os.getenv("OPENAI_COMPAT_BASE_URL", "").strip())
        and bool(os.getenv("OPENAI_COMPAT_API_KEY", "").strip())
    )


@pytest.mark.live_provider
@pytest.mark.skipif(
    not _live_enabled(),
    reason="Opt-in live provider test skipped (set RUN_LIVE_PROVIDER_TESTS=1, OPENAI_COMPAT_BASE_URL, OPENAI_COMPAT_API_KEY)",
)
def test_live_openai_compatible_chat_completion(tmp_path: Path):
    model = os.getenv("OPENAI_COMPAT_TEST_MODEL", "openai/gpt-oss-20b")
    routed_model = model if "/" in model else f"openai/{model}"
    settings = Settings(
        api_keys=("live-test-local-gateway-key",),
        primary_provider="openai_compatible",
        fallback_provider="mock",
        max_retries=1,
        retry_backoff_ms=200,
        rate_limit_requests=10,
        rate_limit_window_seconds=60,
        sqlite_path=str(tmp_path / "live_events.db"),
        timeout_seconds=25.0,
        openai_base_url=os.environ["OPENAI_COMPAT_BASE_URL"],
        openai_api_key=os.environ["OPENAI_COMPAT_API_KEY"],
        circuit_failure_threshold=2,
        circuit_recovery_seconds=10,
        environment="test",
    )
    with TestClient(create_app(settings)) as client:
        res = client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer live-test-local-gateway-key"},
            json={
                "model": routed_model,
                "messages": [{"role": "user", "content": "Reply with exactly: OK"}],
                "max_tokens": 512,
                "temperature": 0.0,
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["provider"] == "openai_compatible"
        assert body["choices"][0]["message"]["content"].strip()
        assert body["usage"]["total_tokens"] > 0
