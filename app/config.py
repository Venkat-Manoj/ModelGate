"""Environment-backed configuration for ModelGate."""
from __future__ import annotations

import os
import math
from dataclasses import dataclass


def _int(name: str, default: int, minimum: int = 1) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    return value


def _float(name: str, default: float, minimum: float) -> float:
    try:
        value = float(os.getenv(name, str(default)))
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc
    if not math.isfinite(value) or value < minimum:
        raise ValueError(f"{name} must be finite and at least {minimum}")
    return value


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    cleaned = raw.strip().lower()
    if cleaned in {"1", "true", "yes", "on"}:
        return True
    if cleaned in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean")


@dataclass(frozen=True)
class Settings:
    api_keys: tuple[str, ...]
    primary_provider: str
    fallback_provider: str | None
    max_retries: int
    retry_backoff_ms: int
    rate_limit_requests: int
    rate_limit_window_seconds: int
    sqlite_path: str
    timeout_seconds: float
    openai_base_url: str | None
    openai_api_key: str | None
    circuit_failure_threshold: int
    circuit_recovery_seconds: int
    environment: str = "development"
    redis_url: str | None = None
    redis_key_prefix: str = "modelgate"
    redis_fail_open: bool = True
    database_url: str | None = None
    db_pool_size: int = 5
    db_max_overflow: int = 10
    db_auto_create: bool = True
    admin_api_keys: tuple[str, ...] = ()
    metrics_auth_token: str | None = None
    cors_origins: tuple[str, ...] = ()

    @classmethod
    def from_env(cls) -> "Settings":
        environment = os.getenv("MODEL_GATEWAY_ENV", "development").strip().lower()
        if environment not in {"development", "test", "production"}:
            raise ValueError("MODEL_GATEWAY_ENV must be development, test, or production")

        raw_keys = os.getenv(
            "MODEL_GATEWAY_API_KEYS",
            "dev-key-local-only" if environment == "development" else "",
        )
        keys = tuple(part.strip() for part in raw_keys.split(",") if part.strip())
        if not keys:
            raise ValueError("MODEL_GATEWAY_API_KEYS must contain at least one key")

        raw_admin_keys = os.getenv("MODEL_GATEWAY_ADMIN_API_KEYS", "")
        admin_keys = tuple(part.strip() for part in raw_admin_keys.split(",") if part.strip())

        for label, group in (("MODEL_GATEWAY_API_KEYS", keys), ("MODEL_GATEWAY_ADMIN_API_KEYS", admin_keys)):
            for key in group:
                if key.startswith("sha256:"):
                    digest = key[len("sha256:"):]
                    if len(digest) != 64 or any(c not in "0123456789abcdefABCDEF" for c in digest):
                        raise ValueError(f"{label} contains a malformed sha256: key digest")
                elif environment == "production" and (
                    key.lower() in {"dev-key-local-only", "replace-with-a-long-random-secret", "changeme"}
                    or len(key) < 32
                ):
                    raise ValueError(
                        f"Production requires non-placeholder {label} values of at least 32 characters"
                    )

        metrics_auth_token = os.getenv("MODEL_GATEWAY_METRICS_TOKEN", "").strip() or None
        raw_cors = os.getenv("MODEL_GATEWAY_CORS_ORIGINS", "")
        cors_origins = tuple(origin.strip().rstrip("/") for origin in raw_cors.split(",") if origin.strip())
        if environment == "production" and "*" in cors_origins:
            raise ValueError("Wildcard '*' in MODEL_GATEWAY_CORS_ORIGINS is not allowed in production")

        fallback = os.getenv("MODEL_GATEWAY_FALLBACK_PROVIDER", "").strip() or None
        primary = os.getenv("MODEL_GATEWAY_PRIMARY_PROVIDER", "mock").strip()
        if not primary:
            raise ValueError("MODEL_GATEWAY_PRIMARY_PROVIDER must not be empty")
        if fallback == primary:
            raise ValueError("MODEL_GATEWAY_FALLBACK_PROVIDER must differ from the primary provider")
        base_url = os.getenv("OPENAI_COMPAT_BASE_URL", "").strip() or None
        api_key = os.getenv("OPENAI_COMPAT_API_KEY", "").strip() or None
        redis_url = os.getenv("MODEL_GATEWAY_REDIS_URL", os.getenv("REDIS_URL", "")).strip() or None
        redis_key_prefix = os.getenv("MODEL_GATEWAY_REDIS_KEY_PREFIX", "modelgate").strip() or "modelgate"
        database_url = os.getenv("MODEL_GATEWAY_DATABASE_URL", os.getenv("DATABASE_URL", "")).strip() or None
        if database_url is not None and not database_url.startswith(("postgresql", "postgres://", "sqlite")):
            raise ValueError("MODEL_GATEWAY_DATABASE_URL must be a postgresql or sqlite URL")
        default_auto_create = environment != "production" or database_url is None or database_url.startswith("sqlite")
        return cls(
            environment=environment,
            api_keys=keys,
            primary_provider=primary,
            fallback_provider=fallback,
            max_retries=_int("MODEL_GATEWAY_MAX_RETRIES", 1, 0),
            retry_backoff_ms=_int("MODEL_GATEWAY_RETRY_BACKOFF_MS", 150, 0),
            rate_limit_requests=_int("MODEL_GATEWAY_RATE_LIMIT_REQUESTS", 30),
            rate_limit_window_seconds=_int("MODEL_GATEWAY_RATE_LIMIT_WINDOW_SECONDS", 60),
            sqlite_path=os.getenv("MODEL_GATEWAY_SQLITE_PATH", "./data/modelgate.db"),
            timeout_seconds=_float("MODEL_GATEWAY_TIMEOUT_SECONDS", 20.0, 0.1),
            openai_base_url=base_url,
            openai_api_key=api_key,
            circuit_failure_threshold=_int("MODEL_GATEWAY_CIRCUIT_FAILURE_THRESHOLD", 3),
            circuit_recovery_seconds=_int("MODEL_GATEWAY_CIRCUIT_RECOVERY_SECONDS", 20),
            redis_url=redis_url,
            redis_key_prefix=redis_key_prefix,
            redis_fail_open=_bool("MODEL_GATEWAY_REDIS_FAIL_OPEN", True),
            database_url=database_url,
            db_pool_size=_int("MODEL_GATEWAY_DB_POOL_SIZE", 5),
            db_max_overflow=_int("MODEL_GATEWAY_DB_MAX_OVERFLOW", 10, 0),
            db_auto_create=_bool("MODEL_GATEWAY_DB_AUTO_CREATE", default_auto_create),
            admin_api_keys=admin_keys,
            metrics_auth_token=metrics_auth_token,
            cors_origins=cors_origins,
        )
