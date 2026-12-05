from __future__ import annotations

import asyncio
import time
from collections import defaultdict


class FixedWindowRateLimiter:
    """Single-process fixed-window limiter. Use Redis for multi-worker deployments."""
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
