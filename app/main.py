from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import re
import sqlite3
import time
import uuid
from contextlib import asynccontextmanager
from typing import Annotated, Any
import httpx
from fastapi import FastAPI, Header, HTTPException, Request, Depends, Response
from fastapi.middleware.cors import CORSMiddleware

from app.config import Settings
from app.gateway import CircuitBreaker, ModelGateway, ProviderUnavailable, RedisCircuitBreaker
from app.metrics import GatewayMetrics
from app.logging_config import configure_logging
from app.providers.mock import MockProvider
from app.providers.openai_compatible import OpenAICompatibleProvider
from app.rate_limit import (
    FixedWindowRateLimiter,
    RateLimiterUnavailable,
    RedisFixedWindowRateLimiter,
)
from app.schemas import ChatCompletionRequest, ChatCompletionResponse, ChatChoice, ChatMessage, Usage
from app.storage import EventStore

logger = logging.getLogger("modelgate.api")
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def verify_bearer_key(supplied: str, configured_keys: tuple[str, ...]) -> bool:
    if not supplied or not configured_keys:
        return False
    supplied_digest = hashlib.sha256(supplied.encode("utf-8")).hexdigest()
    valid = False
    for candidate in configured_keys:
        if candidate.startswith("sha256:"):
            valid |= hmac.compare_digest(supplied_digest, candidate[len("sha256:"):].lower())
        else:
            valid |= hmac.compare_digest(supplied, candidate)
    return valid


def create_app(
    settings: Settings | None = None,
    providers: dict | None = None,
    redis_client: Any = None,
) -> FastAPI:
    configure_logging()
    settings = settings or Settings.from_env()
    registry = providers if providers is not None else {"mock": MockProvider()}
    shared_http_client: httpx.AsyncClient | None = None
    if providers is None and settings.openai_base_url and settings.openai_api_key:
        shared_http_client = httpx.AsyncClient(
            timeout=settings.timeout_seconds,
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=20),
        )
        registry["openai_compatible"] = OpenAICompatibleProvider(
            base_url=settings.openai_base_url,
            api_key=settings.openai_api_key,
            timeout_seconds=settings.timeout_seconds,
            client=shared_http_client,
        )

    owns_redis = False
    if redis_client is None and settings.redis_url:
        import redis.asyncio as aioredis

        redis_client = aioredis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_timeout=2.0,
            socket_connect_timeout=2.0,
        )
        owns_redis = True

    if redis_client is not None:
        breaker: CircuitBreaker | RedisCircuitBreaker = RedisCircuitBreaker(
            redis_client=redis_client,
            failure_threshold=settings.circuit_failure_threshold,
            recovery_seconds=settings.circuit_recovery_seconds,
            key_prefix=settings.redis_key_prefix,
            probe_ttl_seconds=max(settings.timeout_seconds + 2.0, 5.0),
            providers=tuple(sorted(registry.keys())),
        )
        limiter: FixedWindowRateLimiter | RedisFixedWindowRateLimiter = RedisFixedWindowRateLimiter(
            redis_client=redis_client,
            limit=settings.rate_limit_requests,
            window_seconds=settings.rate_limit_window_seconds,
            key_prefix=settings.redis_key_prefix,
            fail_open=settings.redis_fail_open,
        )
    else:
        breaker = CircuitBreaker(
            failure_threshold=settings.circuit_failure_threshold,
            recovery_seconds=settings.circuit_recovery_seconds,
        )
        limiter = FixedWindowRateLimiter(
            limit=settings.rate_limit_requests,
            window_seconds=settings.rate_limit_window_seconds,
        )

    metrics = GatewayMetrics()
    gateway = ModelGateway(
        providers=registry,
        primary_provider=settings.primary_provider,
        fallback_provider=settings.fallback_provider,
        max_retries=settings.max_retries,
        retry_backoff_ms=settings.retry_backoff_ms,
        circuit=breaker,
        timeout_seconds=settings.timeout_seconds,
        metrics=metrics,
    )
    if settings.database_url:
        from sqlalchemy.exc import SQLAlchemyError
        from app.db import SQLAlchemyEventStore

        store: Any = SQLAlchemyEventStore(
            settings.database_url,
            pool_size=settings.db_pool_size,
            max_overflow=settings.db_max_overflow,
            create_tables=settings.db_auto_create,
        )
        store_errors: tuple[type[Exception], ...] = (sqlite3.Error, SQLAlchemyError)
    else:
        store = EventStore(settings.sqlite_path)
        store_errors = (sqlite3.Error,)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            if shared_http_client is not None:
                await shared_http_client.aclose()
            if owns_redis and redis_client is not None:
                await limiter.aclose()
            store.close()

    app = FastAPI(
        title="ModelGate API Gateway",
        description="A small, observable gateway for chat-completion providers.",
        version="0.2.0",
        lifespan=lifespan,
    )
    app.state.gateway = gateway
    app.state.providers = registry
    app.state.store = store
    app.state.metrics = metrics
    app.state.breaker = breaker
    app.state.limiter = limiter

    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(settings.cors_origins),
            allow_credentials=False,
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
            expose_headers=["X-Request-ID", "Retry-After"],
        )

    @app.middleware("http")
    async def correlate_requests(request: Request, call_next):
        supplied = request.headers.get("X-Request-ID", "")
        request_id = supplied if _REQUEST_ID_RE.fullmatch(supplied) else uuid.uuid4().hex
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    rate_backend = "redis" if redis_client is not None else "memory"

    def _extract_bearer(authorization: str | None) -> str:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="Missing bearer API key")
        return authorization.removeprefix("Bearer ").strip()

    async def _enforce_rate_limit(key: str) -> None:
        try:
            allowed, retry_after = await limiter.check(key)
        except RateLimiterUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        if not allowed:
            metrics.rate_limit_rejections.labels(backend=rate_backend).inc()
            raise HTTPException(
                status_code=429,
                detail="Rate limit exceeded",
                headers={"Retry-After": str(retry_after)},
            )

    async def authenticate(authorization: Annotated[str | None, Header()] = None) -> str:
        supplied = _extract_bearer(authorization)
        if not (
            verify_bearer_key(supplied, settings.api_keys)
            or verify_bearer_key(supplied, settings.admin_api_keys)
        ):
            raise HTTPException(status_code=401, detail="Invalid API key")
        await _enforce_rate_limit(supplied)
        return supplied

    async def require_admin(authorization: Annotated[str | None, Header()] = None) -> str:
        supplied = _extract_bearer(authorization)
        is_admin = verify_bearer_key(supplied, settings.admin_api_keys)
        is_user = verify_bearer_key(supplied, settings.api_keys)
        if not (is_admin or is_user):
            raise HTTPException(status_code=401, detail="Invalid API key")
        if settings.admin_api_keys and not is_admin:
            raise HTTPException(status_code=403, detail="Admin API key required")
        await _enforce_rate_limit(supplied)
        return supplied

    @app.get("/health/live", tags=["health"])
    async def liveness():
        return {"status": "alive"}

    @app.get("/health/ready", tags=["health"])
    async def readiness():
        event_store_ok = bool(store.available) and await asyncio.to_thread(store.ping)
        components: dict[str, bool] = {
            "providers": bool(registry),
            "event_store": event_store_ok,
        }
        if redis_client is not None:
            components["redis"] = await limiter.ping()
        if not all(components.values()):
            raise HTTPException(
                status_code=503,
                detail={"status": "not_ready", "components": components},
            )
        return {
            "status": "ready",
            "providers": sorted(registry.keys()),
            "components": components,
        }

    @app.get("/metrics", tags=["observability"])
    async def prometheus_metrics(authorization: Annotated[str | None, Header()] = None):
        if settings.metrics_auth_token:
            supplied = _extract_bearer(authorization)
            allowed_tokens = (settings.metrics_auth_token,) + settings.admin_api_keys
            if not verify_bearer_key(supplied, allowed_tokens):
                raise HTTPException(status_code=401, detail="Invalid metrics bearer token")
        payload, content_type = metrics.render()
        return Response(content=payload, media_type=content_type)

    @app.get("/v1/models", tags=["models"])
    async def models(_: str = Depends(authenticate)):
        model_ids = ["mock"] if "mock" in registry else []
        if "openai_compatible" in registry:
            model_ids.append("openai/<upstream-model-name>")
        return {"object": "list", "data": [{"id": model_id, "object": "model"} for model_id in model_ids]}

    @app.get("/admin/providers", tags=["admin"])
    async def provider_status(_: str = Depends(require_admin)):
        return {"configured": sorted(registry.keys()), "circuits": await breaker.snapshot_async()}

    @app.get("/admin/events", tags=["admin"])
    async def recent_events(limit: int = 20, _: str = Depends(require_admin)):
        try:
            return {"events": await asyncio.to_thread(store.recent, limit)}
        except store_errors as exc:
            logger.error("event_query_failed", extra={"error_type": type(exc).__name__})
            raise HTTPException(status_code=503, detail="Event store unavailable") from exc

    @app.post("/v1/chat/completions", response_model=ChatCompletionResponse, tags=["completions"])
    async def chat_completions(payload: ChatCompletionRequest, request: Request,
                               _: str = Depends(authenticate)):
        if payload.stream:
            raise HTTPException(status_code=501, detail="Streaming is not implemented in this version")

        request_id = request.state.request_id
        prompt_text = "\n".join(f"{item.role}:{item.content}" for item in payload.messages)
        start = time.perf_counter()
        provider_name = gateway.route(payload.model)[0]
        status = "error"
        prompt_tokens = completion_tokens = None
        try:
            provider_name, result = await gateway.complete(
                model=payload.model,
                messages=payload.messages,
                temperature=payload.temperature,
                max_tokens=payload.max_tokens,
            )
            prompt_tokens = int(result["prompt_tokens"])
            completion_tokens = int(result["completion_tokens"])
            status = "success"
            latency = time.perf_counter() - start
            metrics.requests.labels(provider=provider_name, status=status).inc()
            metrics.latency.labels(provider=provider_name).observe(latency)
            return ChatCompletionResponse(
                id=result.get("id", f"mg-{request_id[:12]}"),
                created=int(result.get("created", time.time())),
                model=payload.model,
                choices=[ChatChoice(
                    index=0,
                    message=ChatMessage(role="assistant", content=result["content"]),
                    finish_reason=result.get("finish_reason", "stop"),
                )],
                usage=Usage(
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=prompt_tokens + completion_tokens,
                ),
                provider=provider_name,
                request_id=request_id,
            )
        except ProviderUnavailable as exc:
            metrics.requests.labels(provider=provider_name, status=status).inc()
            metrics.latency.labels(provider=provider_name).observe(time.perf_counter() - start)
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        finally:
            latency_ms = (time.perf_counter() - start) * 1000
            logger.info("chat_request_completed", extra={
                "request_id": request_id, "provider": provider_name,
                "status": status, "latency_ms": round(latency_ms, 3),
            })
            try:
                await asyncio.to_thread(
                    store.record,
                    request_id=request_id,
                    provider=provider_name,
                    model=payload.model,
                    status=status,
                    latency_ms=latency_ms,
                    prompt=prompt_text,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    error_type=None if status == "success" else "provider_error",
                )
            except store_errors as exc:
                logger.error("event_write_failed", extra={
                    "request_id": request_id, "error_type": type(exc).__name__,
                })

    return app


app = create_app()
