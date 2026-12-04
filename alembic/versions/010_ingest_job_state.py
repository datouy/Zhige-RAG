"""Add shared ingest jobs and worker leases.

Revision ID: 010_ingest_job_state
Revises: 009_acl_templates_webhooks
Create Date: 2026-12-04
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

from src.db.models import Base


revision: str = "010_ingest_job_state"
down_revision: Union[str, None] = "009_acl_templates_webhooks"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    Base.metadata.create_all(
        bind=bind,
        tables=[
            Base.metadata.tables["ingest_jobs"],
            Base.metadata.tables["ingest_worker_leases"],
        ],
    )


def downgrade() -> None:
    op.drop_table("ingest_worker_leases")
    op.drop_table("ingest_jobs")
