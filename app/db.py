from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import logging
import os

from sqlalchemy import DateTime, Float, Index, Integer, String, create_engine, desc, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker
from sqlalchemy.pool import StaticPool

logger = logging.getLogger("modelgate.db")


def normalize_database_url(url: str) -> str:
    cleaned = url.strip()
    if cleaned.startswith("postgres://"):
        return "postgresql+psycopg://" + cleaned[len("postgres://"):]
    if cleaned.startswith("postgresql://"):
        return "postgresql+psycopg://" + cleaned[len("postgresql://"):]
    return cleaned


class Base(DeclarativeBase):
    pass


class RequestEvent(Base):
    __tablename__ = "request_events"
    __table_args__ = (
        Index("ix_request_events_created_at", "created_at"),
        Index("ix_request_events_request_id", "request_id"),
        Index("ix_request_events_provider_status", "provider", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_id: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    latency_ms: Mapped[float] = mapped_column(Float, nullable=False)
    prompt_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_type: Mapped[str | None] = mapped_column(String(64), nullable=True)


def build_engine(
    database_url: str,
    *,
    pool_size: int = 5,
    max_overflow: int = 10,
) -> Engine:
    normalized = normalize_database_url(database_url)
    if normalized.startswith("sqlite"):
        sqlite_path = normalized.removeprefix("sqlite:///")
        if sqlite_path and sqlite_path != ":memory:":
            parent = os.path.dirname(os.path.abspath(sqlite_path))
            if parent:
                os.makedirs(parent, exist_ok=True)
        kwargs: dict = {"connect_args": {"check_same_thread": False}}
        if normalized in {"sqlite://", "sqlite:///:memory:"}:
            kwargs["poolclass"] = StaticPool
        return create_engine(normalized, future=True, **kwargs)

    return create_engine(
        normalized,
        future=True,
        pool_pre_ping=True,
        pool_size=pool_size,
        max_overflow=max_overflow,
    )


class SQLAlchemyEventStore:
    """SQLAlchemy-backed audit event store supporting PostgreSQL (pooled) and SQLite."""

    def __init__(
        self,
        database_url: str,
        *,
        pool_size: int = 5,
        max_overflow: int = 10,
        create_tables: bool = True,
    ):
        self.database_url = normalize_database_url(database_url)
        self.available = True
        self.engine: Engine | None = None
        self._session_factory: sessionmaker[Session] | None = None
        try:
            self.engine = build_engine(
                self.database_url,
                pool_size=pool_size,
                max_overflow=max_overflow,
            )
            self._session_factory = sessionmaker(bind=self.engine, expire_on_commit=False)
            if create_tables:
                Base.metadata.create_all(bind=self.engine, checkfirst=True)
            else:
                with self.engine.connect() as conn:
                    conn.execute(text("SELECT 1"))
        except (OSError, SQLAlchemyError) as exc:
            self.available = False
            logger.error("sqlalchemy_store_init_failed", extra={"error_type": type(exc).__name__})

    @staticmethod
    def hash_prompt(text_value: str) -> str:
        return hashlib.sha256(text_value.encode("utf-8")).hexdigest()

    def ping(self) -> bool:
        if not self.available or self.engine is None:
            return False
        try:
            with self.engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            return True
        except SQLAlchemyError:
            return False

    def record(
        self,
        *,
        request_id: str,
        provider: str,
        model: str,
        status: str,
        latency_ms: float,
        prompt: str,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        error_type: str | None = None,
    ) -> None:
        if not self.available or self._session_factory is None:
            raise SQLAlchemyError("Event store is unavailable")
        event = RequestEvent(
            request_id=request_id,
            created_at=datetime.now(timezone.utc),
            provider=provider,
            model=model,
            status=status,
            latency_ms=latency_ms,
            prompt_hash=self.hash_prompt(prompt),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            error_type=error_type,
        )
        with self._session_factory() as session:
            session.add(event)
            session.commit()

    def recent(self, limit: int = 20) -> list[dict]:
        if not self.available or self._session_factory is None:
            raise SQLAlchemyError("Event store is unavailable")
        bounded = min(max(limit, 1), 100)
        with self._session_factory() as session:
            rows = session.execute(
                select(RequestEvent).order_by(desc(RequestEvent.id)).limit(bounded)
            ).scalars().all()
            return [
                {
                    "id": row.id,
                    "request_id": row.request_id,
                    "created_at": (
                        row.created_at.isoformat()
                        if hasattr(row.created_at, "isoformat")
                        else str(row.created_at)
                    ),
                    "provider": row.provider,
                    "model": row.model,
                    "status": row.status,
                    "latency_ms": row.latency_ms,
                    "prompt_hash": row.prompt_hash,
                    "prompt_tokens": row.prompt_tokens,
                    "completion_tokens": row.completion_tokens,
                    "error_type": row.error_type,
                }
                for row in rows
            ]

    def close(self) -> None:
        if self.engine is not None:
            self.engine.dispose()
