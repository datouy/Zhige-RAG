"""Add digital-employee profiles, run ledger, budgets and organization learning.

Revision ID: 012_digital_employee_operations
Revises: 011_decision_case_operations
Create Date: 2026-12-13
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from src.db.models import Base


revision: str = "012_digital_employee_operations"
down_revision: Union[str, None] = "011_decision_case_operations"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_AGENT_COLUMNS = {
    "role_code": sa.Column("role_code", sa.String(80), nullable=True),
    "department": sa.Column("department", sa.String(100), nullable=True),
    "scope_json": sa.Column("scope_json", sa.Text(), nullable=False, server_default="{}"),
    "sla_json": sa.Column("sla_json", sa.Text(), nullable=False, server_default="{}"),
    "cost_budget_json": sa.Column("cost_budget_json", sa.Text(), nullable=False, server_default="{}"),
    "shift_json": sa.Column("shift_json", sa.Text(), nullable=False, server_default="{}"),
    "escalation_json": sa.Column("escalation_json", sa.Text(), nullable=False, server_default="[]"),
    "status": sa.Column("status", sa.String(20), nullable=False, server_default="active"),
}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing = {column["name"] for column in inspector.get_columns("saved_agents")}
    for name, column in _AGENT_COLUMNS.items():
        if name not in existing:
            op.add_column("saved_agents", column)
    member_columns = {
        column["name"] for column in sa.inspect(bind).get_columns("knowledge_base_members")
    }
    member_indexes = {
        item["name"]
        for item in sa.inspect(bind).get_indexes("knowledge_base_members")
    }
    if "source_group_id" not in member_columns:
        op.add_column(
            "knowledge_base_members",
            sa.Column("source_group_id", sa.String(36), nullable=True),
        )
    if "ix_knowledge_base_members_source_group_id" not in member_indexes:
        op.create_index(
            "ix_knowledge_base_members_source_group_id",
            "knowledge_base_members",
            ["source_group_id"],
            unique=False,
        )
    agent_indexes = {
        item["name"] for item in sa.inspect(bind).get_indexes("saved_agents")
    }
    for name, column in (
        ("ix_saved_agents_role_code", "role_code"),
        ("ix_saved_agents_department", "department"),
        ("ix_saved_agents_status", "status"),
    ):
        if name not in agent_indexes:
            op.create_index(name, "saved_agents", [column], unique=False)

    Base.metadata.create_all(
        bind=bind,
        tables=[
            Base.metadata.tables["agent_runs"],
            Base.metadata.tables["cost_ledger"],
            Base.metadata.tables["agent_delegations"],
            Base.metadata.tables["organization_learning"],
            Base.metadata.tables["organization_groups"],
            Base.metadata.tables["group_knowledge_access"],
        ],
    )


def downgrade() -> None:
    for table in (
        "group_knowledge_access",
        "organization_groups",
        "organization_learning",
        "agent_delegations",
        "cost_ledger",
        "agent_runs",
    ):
        op.drop_table(table)
    op.drop_index(
        "ix_knowledge_base_members_source_group_id",
        table_name="knowledge_base_members",
    )
    op.drop_column("knowledge_base_members", "source_group_id")
    for name in (
        "ix_saved_agents_status",
        "ix_saved_agents_department",
        "ix_saved_agents_role_code",
    ):
        op.drop_index(name, table_name="saved_agents")
    for name in reversed(list(_AGENT_COLUMNS)):
        op.drop_column("saved_agents", name)
