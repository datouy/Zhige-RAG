"""Add document versions, structured tables, assets and governance reminders.

Revision ID: 008_document_governance_assets
Revises: 007_source_connectors
Create Date: 2026-12-01
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from src.db.models import Base


revision: str = "008_document_governance_assets"
down_revision: Union[str, None] = "007_source_connectors"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_NEW_TABLES = (
    "document_versions",
    "document_tables",
    "document_assets",
    "governance_reminders",
)


def upgrade() -> None:
    bind = op.get_bind()
    Base.metadata.create_all(
        bind=bind,
        tables=[Base.metadata.tables[name] for name in _NEW_TABLES],
    )
    existing = {column["name"] for column in sa.inspect(bind).get_columns("document_records")}
    additions = [
        ("responsible_user_id", sa.String(36)),
        ("responsible_name", sa.String(128)),
        ("review_interval_days", sa.Integer(), False, "90"),
        ("effective_at", sa.DateTime()),
        ("valid_until", sa.DateTime()),
        ("last_reviewed_at", sa.DateTime()),
        ("current_version_id", sa.String(36)),
    ]
    for item in additions:
        name, column_type, *rest = item
        if name in existing:
            continue
        nullable = rest[0] if rest else True
        server_default = rest[1] if len(rest) > 1 else None
        op.add_column(
            "document_records",
            sa.Column(name, column_type, nullable=nullable, server_default=server_default),
        )


def downgrade() -> None:
    for name in reversed(_NEW_TABLES):
        op.drop_table(name)
    for name in (
        "current_version_id",
        "last_reviewed_at",
        "valid_until",
        "effective_at",
        "review_interval_days",
        "responsible_name",
        "responsible_user_id",
    ):
        op.drop_column("document_records", name)
