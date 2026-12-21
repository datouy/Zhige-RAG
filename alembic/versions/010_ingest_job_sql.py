"""Move durable ingestion jobs and worker leases into relational storage.

Revision ID: 010_ingest_job_sql
Revises: 009_acl_templates_webhooks
Create Date: 2026-12-21
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

from src.db.models import Base


revision: str = "010_ingest_job_sql"
down_revision: Union[str, None] = "009_acl_templates_webhooks"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    Base.metadata.create_all(
        bind=bind,
        tables=[
            Base.metadata.tables["ingest_jobs"],
            Base.metadata.tables["ingest_worker_heartbeats"],
        ],
    )


def downgrade() -> None:
    op.drop_table("ingest_worker_heartbeats")
    op.drop_table("ingest_jobs")
