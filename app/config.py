"""Environment-backed configuration for ModelGate."""
from __future__ import annotations

import os
import math
from dataclasses import dataclass


def _int(name: str, default: int, minimum: int = 1) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        value = default
    return max(minimum, value)


def _float(name: str, default: float, minimum: float) -> float:
    try:
        value = float(os.getenv(name, str(default)))
    except ValueError:
        value = default
    if not math.isfinite(value) or value < minimum:
        return default
    return value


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

    @classmethod
    def from_env(cls) -> "Settings":
        raw_keys = os.getenv("MODEL_GATEWAY_API_KEYS", "dev-key-local-only")
        keys = tuple(part.strip() for part in raw_keys.split(",") if part.strip())
        if not keys:
            raise ValueError("MODEL_GATEWAY_API_KEYS must contain at least one key")

        fallback = os.getenv("MODEL_GATEWAY_FALLBACK_PROVIDER", "").strip() or None
        base_url = os.getenv("OPENAI_COMPAT_BASE_URL", "").strip() or None
        api_key = os.getenv("OPENAI_COMPAT_API_KEY", "").strip() or None
        return cls(
            api_keys=keys,
            primary_provider=os.getenv("MODEL_GATEWAY_PRIMARY_PROVIDER", "mock").strip(),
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
        )
