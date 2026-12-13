"""Add knowledge-driven decision cases.

Revision ID: 010_decision_cases
Revises: 009_acl_templates_webhooks
Create Date: 2026-12-13
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

from src.db.models import Base


revision: str = "010_decision_cases"
down_revision: Union[str, None] = "009_acl_templates_webhooks"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    Base.metadata.create_all(
        bind=bind,
        tables=[Base.metadata.tables["decision_cases"]],
    )


def downgrade() -> None:
    op.drop_table("decision_cases")
