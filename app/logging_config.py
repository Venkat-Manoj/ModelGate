"""Small JSON logger for application events without request content or credentials."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone


class JsonEventFormatter(logging.Formatter):
    _fields = ("request_id", "provider", "status", "latency_ms", "error_type", "attempt")

    def format(self, record: logging.LogRecord) -> str:
        event = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname.lower(),
            "logger": record.name,
            "event": record.getMessage(),
        }
        for field in self._fields:
            value = getattr(record, field, None)
            if value is not None:
                event[field] = value
        return json.dumps(event, separators=(",", ":"), ensure_ascii=True)


def configure_logging() -> None:
    logger = logging.getLogger("modelgate")
    if logger.handlers:
        return
    handler = logging.StreamHandler()
    handler.setFormatter(JsonEventFormatter())
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
