from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections import defaultdict
from typing import Any, Protocol

try:
    from redis.exceptions import RedisError
except ImportError:  # pragma: no cover - optional dependency fallback
    class RedisError(Exception):
        pass


logger = logging.getLogger("modelgate.rate_limit")

_REDIS_FIXED_WINDOW_LUA = """
local current = redis.call("INCR", KEYS[1])
if current == 1 then
    redis.call("EXPIRE", KEYS[1], tonumber(ARGV[1]))
end
if current > tonumber(ARGV[2]) then
    return {0, tonumber(ARGV[3])}
end
return {1, 0}
"""


class RateLimiterUnavailable(RuntimeError):
    """Raised when distributed rate limiting is unavailable and fail-open is disabled."""


class RateLimiter(Protocol):
    async def check(self, key: str) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds)."""

    async def ping(self) -> bool:
        """Check whether the rate limiter backend is healthy."""

    async def aclose(self) -> None:
        """Release any backend resources."""


class FixedWindowRateLimiter:
    """Single-process fixed-window limiter. Use RedisFixedWindowRateLimiter for multi-worker deployments."""

    def __init__(self, *, limit: int, window_seconds: int):
        self.limit = limit
        self.window_seconds = window_seconds
        self._windows: dict[str, tuple[int, int]] = defaultdict(lambda: (0, 0))
        self._lock = asyncio.Lock()

    async def check(self, key: str) -> tuple[bool, int]:
        now = int(time.time())
        window_start = now - (now % self.window_seconds)
        async with self._lock:
            stored_start, count = self._windows[key]
            if stored_start != window_start:
                stored_start, count = window_start, 0
            if count >= self.limit:
                retry_after = max(1, self.window_seconds - (now - window_start))
                self._windows[key] = (stored_start, count)
                return False, retry_after
            self._windows[key] = (stored_start, count + 1)
            return True, 0

    async def ping(self) -> bool:
        return True

    async def aclose(self) -> None:
        return None


class RedisFixedWindowRateLimiter:
    """Atomic multi-worker fixed-window rate limiter backed by Redis Lua scripting."""

    def __init__(
        self,
        *,
        redis_client: Any,
        limit: int,
        window_seconds: int,
        key_prefix: str = "modelgate",
        fail_open: bool = True,
    ):
        self.redis = redis_client
        self.limit = limit
        self.window_seconds = window_seconds
        self.key_prefix = key_prefix
        self.fail_open = fail_open

    @staticmethod
    def hash_key(key: str) -> str:
        return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]

    async def check(self, key: str) -> tuple[bool, int]:
        now = int(time.time())
        window_start = now - (now % self.window_seconds)
        retry_after = max(1, self.window_seconds - (now - window_start))
        redis_key = f"{self.key_prefix}:ratelimit:{self.hash_key(key)}:{window_start}"
        ttl_seconds = self.window_seconds + 5
        try:
            result = await self.redis.eval(
                _REDIS_FIXED_WINDOW_LUA,
                1,
                redis_key,
                str(ttl_seconds),
                str(self.limit),
                str(retry_after),
            )
            allowed = bool(int(result[0]))
            wait_seconds = int(result[1])
            return allowed, wait_seconds
        except (RedisError, OSError, TimeoutError, ValueError, TypeError, IndexError) as exc:
            logger.warning(
                "redis_rate_limiter_error",
                extra={"error_type": type(exc).__name__},
            )
            if self.fail_open:
                return True, 0
            raise RateLimiterUnavailable("Distributed rate limiter is unavailable") from exc

    async def ping(self) -> bool:
        try:
            return bool(await self.redis.ping())
        except (RedisError, OSError, TimeoutError):
            return False

    async def aclose(self) -> None:
        close_fn = getattr(self.redis, "aclose", None) or getattr(self.redis, "close", None)
        if close_fn is not None:
            result = close_fn()
            if asyncio.iscoroutine(result):
                await result
