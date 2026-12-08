"""Add administrator approvals for installed external plugins.

Revision ID: 016_plugin_approvals
Revises: 015_directory_base_role
Create Date: 2026-12-08
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

from src.db.models import Base


revision: str = "016_plugin_approvals"
down_revision: Union[str, None] = "015_directory_base_role"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    Base.metadata.create_all(
        bind=op.get_bind(),
        tables=[Base.metadata.tables["plugin_approvals"]],
        checkfirst=True,
    )


def downgrade() -> None:
    op.drop_table("plugin_approvals")
