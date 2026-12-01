"""Add ACL templates and connector webhook state.

Revision ID: 009_acl_templates_webhooks
Revises: 008_document_governance_assets
Create Date: 2026-12-01
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from src.db.models import Base


revision: str = "009_acl_templates_webhooks"
down_revision: Union[str, None] = "008_document_governance_assets"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    Base.metadata.create_all(
        bind=bind,
        tables=[Base.metadata.tables["acl_templates"]],
    )
    existing = {
        column["name"] for column in sa.inspect(bind).get_columns("source_connectors")
    }
    additions = (
        ("webhook_secret_ciphertext", sa.Text()),
        ("webhook_last_received_at", sa.DateTime()),
        ("webhook_received_count", sa.Integer(), False, "0"),
    )
    for item in additions:
        name, column_type, *rest = item
        if name in existing:
            continue
        nullable = rest[0] if rest else True
        server_default = rest[1] if len(rest) > 1 else None
        op.add_column(
            "source_connectors",
            sa.Column(name, column_type, nullable=nullable, server_default=server_default),
        )


def downgrade() -> None:
    for name in (
        "webhook_received_count",
        "webhook_last_received_at",
        "webhook_secret_ciphertext",
    ):
        op.drop_column("source_connectors", name)
    op.drop_table("acl_templates")
