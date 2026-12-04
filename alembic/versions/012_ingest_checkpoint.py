"""Add compressed phase checkpoints to durable ingest jobs.

Revision ID: 012_ingest_checkpoint
Revises: 011_raw_storage_key
Create Date: 2026-12-04
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "012_ingest_checkpoint"
down_revision: Union[str, None] = "011_raw_storage_key"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {str(column["name"]) for column in inspector.get_columns("ingest_jobs")}
    if "checkpoint_json" not in columns:
        op.add_column("ingest_jobs", sa.Column("checkpoint_json", sa.Text(), nullable=True))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {str(column["name"]) for column in inspector.get_columns("ingest_jobs")}
    if "checkpoint_json" in columns:
        op.drop_column("ingest_jobs", "checkpoint_json")
