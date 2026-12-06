from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from alembic import command
from alembic.config import Config as AlembicConfig
from fastapi.testclient import TestClient
import pytest
from sqlalchemy.exc import SQLAlchemyError

from app.config import Settings
from app.db import SQLAlchemyEventStore, normalize_database_url
from app.main import create_app


def _settings(tmp_path, db_url: str, *, auto_create: bool = True) -> Settings:
    return Settings(
        api_keys=("db-test-secret",),
        primary_provider="mock",
        fallback_provider=None,
        max_retries=0,
        retry_backoff_ms=0,
        rate_limit_requests=100,
        rate_limit_window_seconds=60,
        sqlite_path=str(tmp_path / "unused.db"),
        timeout_seconds=2.0,
        openai_base_url=None,
        openai_api_key=None,
        circuit_failure_threshold=2,
        circuit_recovery_seconds=5,
        database_url=db_url,
        db_auto_create=auto_create,
    )


def test_normalize_database_url_maps_postgres_schemes_to_psycopg():
    assert normalize_database_url("postgres://u:p@host:5432/db") == "postgresql+psycopg://u:p@host:5432/db"
    assert normalize_database_url("postgresql://u:p@host:5432/db") == "postgresql+psycopg://u:p@host:5432/db"
    assert normalize_database_url("postgresql+psycopg://u:p@host:5432/db") == "postgresql+psycopg://u:p@host:5432/db"
    assert normalize_database_url("sqlite:///./data/test.db") == "sqlite:///./data/test.db"


def test_sqlalchemy_store_concurrent_writes_and_prompt_hashing(tmp_path):
    db_file = tmp_path / "concurrent.db"
    store = SQLAlchemyEventStore(f"sqlite:///{db_file.as_posix()}")
    assert store.available is True
    assert store.ping() is True

    def write_one(idx: int) -> None:
        store.record(
            request_id=f"req-{idx}",
            provider="mock",
            model="mock",
            status="success",
            latency_ms=1.5,
            prompt=f"sensitive prompt {idx}",
            prompt_tokens=4,
            completion_tokens=3,
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(write_one, range(16)))

    rows = store.recent(limit=20)
    assert len(rows) == 16
    assert all("sensitive prompt" not in str(row) for row in rows)
    store.close()


def test_alembic_upgrade_head_works_with_app_auto_create_disabled(tmp_path, monkeypatch):
    db_file = tmp_path / "alembic_migrated.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    monkeypatch.setenv("MODEL_GATEWAY_DATABASE_URL", db_url)

    alembic_cfg = AlembicConfig("alembic.ini")
    command.upgrade(alembic_cfg, "head")

    app = create_app(_settings(tmp_path, db_url, auto_create=False))
    headers = {"Authorization": "Bearer db-test-secret"}
    with TestClient(app) as client:
        ready = client.get("/health/ready")
        assert ready.status_code == 200
        assert ready.json()["components"] == {"providers": True, "event_store": True}

        res = client.post(
            "/v1/chat/completions",
            headers=headers,
            json={"model": "mock", "messages": [{"role": "user", "content": "alembic check"}]},
        )
        assert res.status_code == 200
        events = client.get("/admin/events", headers=headers).json()["events"]
        assert len(events) == 1
        assert events[0]["prompt_hash"] == SQLAlchemyEventStore.hash_prompt("user:alembic check")


def test_sqlalchemy_failure_does_not_fail_chat_completion(tmp_path, monkeypatch):
    db_file = tmp_path / "fail_isolated.db"
    app = create_app(_settings(tmp_path, f"sqlite:///{db_file.as_posix()}"))
    monkeypatch.setattr(
        app.state.store,
        "record",
        lambda **kwargs: (_ for _ in ()).throw(SQLAlchemyError("connection lost")),
    )
    headers = {"Authorization": "Bearer db-test-secret"}
    with TestClient(app) as client:
        res = client.post(
            "/v1/chat/completions",
            headers=headers,
            json={"model": "mock", "messages": [{"role": "user", "content": "keep serving"}]},
        )
        assert res.status_code == 200


def test_invalid_database_url_rejected(monkeypatch):
    monkeypatch.setenv("MODEL_GATEWAY_DATABASE_URL", "mysql://user:pass@localhost/db")
    with pytest.raises(ValueError, match="postgresql or sqlite"):
        Settings.from_env()
