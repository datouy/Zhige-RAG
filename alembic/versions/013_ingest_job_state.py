"""Add centralized ingestion job state.

Revision ID: 013_ingest_job_state
Revises: 012_digital_employee_operations
Create Date: 2026-12-13
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

from src.db.models import Base


revision: str = "013_ingest_job_state"
down_revision: Union[str, None] = "012_digital_employee_operations"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    Base.metadata.create_all(
        bind=op.get_bind(),
        tables=[
            Base.metadata.tables["ingest_job_state"],
            Base.metadata.tables["worker_leases"],
        ],
    )


def downgrade() -> None:
    op.drop_table("worker_leases")
    op.drop_table("ingest_job_state")
