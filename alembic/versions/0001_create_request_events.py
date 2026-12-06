"""create request_events table

Revision ID: 0001_create_request_events
Revises:
Create Date: 2026-12-06
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0001_create_request_events"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "request_events",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("request_id", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=200), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("latency_ms", sa.Float(), nullable=False),
        sa.Column("prompt_hash", sa.String(length=64), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("error_type", sa.String(length=64), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_request_events_created_at", "request_events", ["created_at"], unique=False)
    op.create_index("ix_request_events_request_id", "request_events", ["request_id"], unique=False)
    op.create_index(
        "ix_request_events_provider_status", "request_events", ["provider", "status"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_request_events_provider_status", table_name="request_events")
    op.drop_index("ix_request_events_request_id", table_name="request_events")
    op.drop_index("ix_request_events_created_at", table_name="request_events")
    op.drop_table("request_events")
