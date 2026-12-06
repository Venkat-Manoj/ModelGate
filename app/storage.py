from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
import logging
from datetime import datetime, timezone

logger = logging.getLogger("modelgate.storage")


class EventStore:
    """SQLite event log. Stores a prompt hash, never the raw prompt or completion."""
    def __init__(self, path: str):
        self.path = path
        self._lock = threading.Lock()
        self._memory_connection: sqlite3.Connection | None = None
        self.available = True
        try:
            if path == ":memory:":
                # Keep one connection alive: each new sqlite3.connect(":memory:")
                # creates a separate database, so per-operation connections lose the schema.
                self._memory_connection = sqlite3.connect(
                    path, timeout=10, check_same_thread=False
                )
                self._memory_connection.row_factory = sqlite3.Row
            else:
                os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            self._initialize()
        except (OSError, sqlite3.Error) as exc:
            self.available = False
            logger.error("event_store_initialization_failed", extra={"error_type": type(exc).__name__})

    def _connect(self) -> sqlite3.Connection:
        if self._memory_connection is not None:
            return self._memory_connection
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
        with self._lock, self._connect() as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS request_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    request_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    model TEXT NOT NULL,
                    status TEXT NOT NULL,
                    latency_ms REAL NOT NULL,
                    prompt_hash TEXT NOT NULL,
                    prompt_tokens INTEGER,
                    completion_tokens INTEGER,
                    error_type TEXT
                )
            """)
            connection.execute("CREATE INDEX IF NOT EXISTS idx_events_created_at ON request_events(created_at)")
            connection.commit()

    @staticmethod
    def hash_prompt(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def record(
        self, *, request_id: str, provider: str, model: str, status: str,
        latency_ms: float, prompt: str, prompt_tokens: int | None = None,
        completion_tokens: int | None = None, error_type: str | None = None,
    ) -> None:
        if not self.available:
            raise sqlite3.OperationalError("Event store is unavailable")
        created_at = datetime.now(timezone.utc).isoformat()
        with self._lock, self._connect() as connection:
            connection.execute(
                """INSERT INTO request_events
                (request_id, created_at, provider, model, status, latency_ms,
                 prompt_hash, prompt_tokens, completion_tokens, error_type)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (request_id, created_at, provider, model, status, latency_ms,
                 self.hash_prompt(prompt), prompt_tokens, completion_tokens, error_type),
            )
            connection.commit()

    def ping(self) -> bool:
        if not self.available:
            return False
        try:
            with self._lock, self._connect() as connection:
                connection.execute("SELECT 1")
            return True
        except sqlite3.Error:
            return False

    def close(self) -> None:
        if self._memory_connection is not None:
            with self._lock:
                self._memory_connection.close()
                self._memory_connection = None

    def recent(self, limit: int = 20) -> list[dict]:
        if not self.available:
            raise sqlite3.OperationalError("Event store is unavailable")
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM request_events ORDER BY id DESC LIMIT ?", (min(max(limit, 1), 100),)
            ).fetchall()
            return [dict(row) for row in rows]
