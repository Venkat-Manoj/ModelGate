from __future__ import annotations

import asyncio
from dataclasses import replace
import logging

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.providers.mock import MockProvider
from app.providers.openai_compatible import OpenAICompatibleProvider, ProviderError
from app.schemas import ChatMessage


@pytest.fixture
def base_settings(tmp_path):
    return Settings(
        api_keys=("test-secret",),
        primary_provider="mock",
        fallback_provider=None,
        max_retries=1,
        retry_backoff_ms=0,
        rate_limit_requests=50,
        rate_limit_window_seconds=60,
        sqlite_path=str(tmp_path / "events.db"),
        timeout_seconds=2.0,
        openai_base_url="https://upstream.invalid/v1",
        openai_api_key="upstream-super-secret-value",
        circuit_failure_threshold=2,
        circuit_recovery_seconds=5,
    )


def _auth():
    return {"Authorization": "Bearer test-secret"}


def _messages():
    return [ChatMessage(role="user", content="hello upstream")]


def test_openai_provider_success_and_usage_normalization():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-123",
                "created": 1700000000,
                "model": "llama-3.3-70b",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 7, "completion_tokens": 2},
            },
        )

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport)
    provider = OpenAICompatibleProvider(
        base_url="https://upstream.invalid/v1/",
        api_key="upstream-super-secret-value",
        client=client,
    )

    async def scenario():
        try:
            return await provider.complete(
                model="llama-3.3-70b",
                messages=_messages(),
                temperature=0.1,
                max_tokens=32,
            )
        finally:
            await client.aclose()

    result = asyncio.run(scenario())
    assert captured["url"] == "https://upstream.invalid/v1/chat/completions"
    assert captured["auth"] == "Bearer upstream-super-secret-value"
    assert result["id"] == "chatcmpl-123"
    assert result["content"] == "ok"
    assert result["prompt_tokens"] == 7
    assert result["completion_tokens"] == 2


def test_openai_provider_handles_null_usage_via_gateway_fallback_estimator(base_settings):
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-null-usage",
                "choices": [{"message": {"role": "assistant", "content": "estimated reply"}}],
                "usage": {"prompt_tokens": None, "completion_tokens": None},
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider(
        base_url="https://upstream.invalid/v1",
        api_key="upstream-super-secret-value",
        client=client,
    )
    app = create_app(base_settings, providers={"openai_compatible": provider, "mock": MockProvider()})
    with TestClient(app) as tc:
        res = tc.post(
            "/v1/chat/completions",
            headers=_auth(),
            json={"model": "openai/gpt-test", "messages": [{"role": "user", "content": "hello"}]},
        )
    assert res.status_code == 200
    body = res.json()
    assert body["provider"] == "openai_compatible"
    assert body["usage"]["prompt_tokens"] >= 1
    assert body["usage"]["completion_tokens"] >= 1


@pytest.mark.parametrize("status_code", [401, 403, 400, 404, 422])
def test_openai_client_and_auth_errors_are_not_retried_and_hide_secrets(base_settings, caplog, status_code):
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status_code, text="upstream rejected bearer upstream-super-secret-value")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider(
        base_url="https://upstream.invalid/v1",
        api_key="upstream-super-secret-value",
        client=client,
    )
    app = create_app(
        replace(base_settings, max_retries=3),
        providers={"openai_compatible": provider},
    )
    with caplog.at_level(logging.WARNING, logger="modelgate"):
        with TestClient(app) as tc:
            res = tc.post(
                "/v1/chat/completions",
                headers=_auth(),
                json={"model": "openai/gpt-test", "messages": [{"role": "user", "content": "secret-prompt"}]},
            )
    assert res.status_code == 502
    assert calls == 1
    assert "upstream-super-secret-value" not in res.text
    assert "upstream-super-secret-value" not in caplog.text
    assert "secret-prompt" not in caplog.text


def test_openai_429_and_503_retry_and_fallback_to_mock(base_settings):
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "0.01"})
        return httpx.Response(503, text="service unavailable")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider(
        base_url="https://upstream.invalid/v1",
        api_key="upstream-super-secret-value",
        client=client,
    )
    settings = replace(
        base_settings,
        primary_provider="openai_compatible",
        fallback_provider="mock",
        max_retries=1,
        circuit_failure_threshold=1,
    )
    app = create_app(settings, providers={"openai_compatible": provider, "mock": MockProvider()})
    with TestClient(app) as tc:
        res = tc.post(
            "/v1/chat/completions",
            headers=_auth(),
            json={"model": "openai/gpt-test", "messages": [{"role": "user", "content": "fallback pls"}]},
        )
        status = tc.get("/admin/providers", headers=_auth()).json()["circuits"]

    assert res.status_code == 200
    assert res.json()["provider"] == "mock"
    assert calls == 2
    assert status["openai_compatible"]["state"] == "open"


def test_openai_timeout_and_invalid_json_classification():
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    timeout_client = httpx.AsyncClient(transport=httpx.MockTransport(timeout_handler))
    timeout_provider = OpenAICompatibleProvider(
        base_url="https://upstream.invalid/v1",
        api_key="key",
        client=timeout_client,
    )
    with pytest.raises(ProviderError) as timeout_exc:
        asyncio.run(timeout_provider.complete(model="m", messages=_messages(), temperature=0.1, max_tokens=10))
    assert timeout_exc.value.retryable is True

    def html_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>bad gateway</html>")

    html_client = httpx.AsyncClient(transport=httpx.MockTransport(html_handler))
    html_provider = OpenAICompatibleProvider(
        base_url="https://upstream.invalid/v1",
        api_key="key",
        client=html_client,
    )
    with pytest.raises(ProviderError) as html_exc:
        asyncio.run(html_provider.complete(model="m", messages=_messages(), temperature=0.1, max_tokens=10))
    assert html_exc.value.retryable is False


def test_empty_provider_prefixed_model_rejected(base_settings):
    client = TestClient(create_app(base_settings))
    res = client.post(
        "/v1/chat/completions",
        headers=_auth(),
        json={"model": "openai/", "messages": [{"role": "user", "content": "hello"}]},
    )
    assert res.status_code == 422
