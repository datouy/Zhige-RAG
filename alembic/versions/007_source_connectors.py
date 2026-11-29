"""Add incremental source connector state.

Revision ID: 007_source_connectors
Revises: 006_restore_enterprise_schema
Create Date: 2026-11-29
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

from src.db.models import Base


revision: str = "007_source_connectors"
down_revision: Union[str, None] = "006_restore_enterprise_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    Base.metadata.create_all(
        bind=op.get_bind(),
        tables=[Base.metadata.tables["source_connectors"]],
    )


def downgrade() -> None:
    op.drop_table("source_connectors")
