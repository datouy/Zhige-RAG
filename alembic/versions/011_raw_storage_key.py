"""Persist the raw object key used by shared and object storage.

Revision ID: 011_raw_storage_key
Revises: 010_ingest_job_state
Create Date: 2026-12-04
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "011_raw_storage_key"
down_revision: Union[str, None] = "010_ingest_job_state"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ``init_db()`` also performs lightweight column upgrades. A database that
    # was started by the application may therefore already have this column
    # while Alembic is still stamped at revision 010. Keep this revision
    # replay-safe instead of failing the next ``upgrade head`` with a duplicate
    # column error.
    inspector = sa.inspect(op.get_bind())
    columns = {
        str(column["name"])
        for column in inspector.get_columns("document_records")
    }
    if "raw_storage_key" not in columns:
        op.add_column(
            "document_records",
            sa.Column("raw_storage_key", sa.String(length=1024), nullable=True),
        )
    if "superseded_raw_storage_keys_json" not in columns:
        op.add_column(
            "document_records",
            sa.Column(
                "superseded_raw_storage_keys_json",
                sa.Text(),
                nullable=False,
                server_default="[]",
            ),
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {
        str(column["name"])
        for column in inspector.get_columns("document_records")
    }
    if "superseded_raw_storage_keys_json" in columns:
        op.drop_column("document_records", "superseded_raw_storage_keys_json")
    if "raw_storage_key" in columns:
        op.drop_column("document_records", "raw_storage_key")
