"""Separate base user authorization from directory-group grants.

Revision ID: 015_directory_base_role
Revises: 014_sso_directory_groups
Create Date: 2026-12-08
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "015_directory_base_role"
down_revision: Union[str, None] = "014_sso_directory_groups"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("users", sa.Column("base_role", sa.String(length=20), nullable=True))
    op.add_column(
        "users",
        sa.Column("base_department", sa.String(length=100), nullable=True),
    )
    op.execute("UPDATE users SET base_role = role WHERE base_role IS NULL")
    op.execute(
        "UPDATE users SET base_department = department WHERE base_department IS NULL"
    )


def downgrade() -> None:
    op.drop_column("users", "base_department")
    op.drop_column("users", "base_role")
