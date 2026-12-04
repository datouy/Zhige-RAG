"""Add visual workflows and revocable public knowledge-base shares.

Revision ID: 013_workflows_public_shares
Revises: 012_ingest_checkpoint
Create Date: 2026-12-04
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

from src.db.models import Base


revision: str = "013_workflows_public_shares"
down_revision: Union[str, None] = "012_ingest_checkpoint"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    Base.metadata.create_all(
        bind=op.get_bind(),
        tables=[
            Base.metadata.tables["agent_workflows"],
            Base.metadata.tables["knowledge_base_shares"],
        ],
        checkfirst=True,
    )


def downgrade() -> None:
    op.drop_table("knowledge_base_shares")
    op.drop_table("agent_workflows")
