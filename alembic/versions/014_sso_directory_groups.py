"""Add OIDC/SAML transactions and SCIM group authorization.

Revision ID: 014_sso_directory_groups
Revises: 013_workflows_public_shares
Create Date: 2026-12-08
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

from src.db.models import Base


revision: str = "014_sso_directory_groups"
down_revision: Union[str, None] = "013_workflows_public_shares"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    Base.metadata.create_all(
        bind=op.get_bind(),
        tables=[
            Base.metadata.tables["sso_transactions"],
            Base.metadata.tables["sso_identities"],
            Base.metadata.tables["directory_groups"],
            Base.metadata.tables["directory_group_members"],
            Base.metadata.tables["directory_group_knowledge_bases"],
        ],
        checkfirst=True,
    )


def downgrade() -> None:
    op.drop_table("directory_group_knowledge_bases")
    op.drop_table("directory_group_members")
    op.drop_table("directory_groups")
    op.drop_table("sso_identities")
    op.drop_table("sso_transactions")
