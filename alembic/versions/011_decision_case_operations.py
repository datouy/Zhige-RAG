"""Add decision event ledger, approvals, sharing, execution and workflow tasks.

Revision ID: 011_decision_case_operations
Revises: 010_decision_cases
Create Date: 2026-12-13
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from src.db.models import Base


revision: str = "011_decision_case_operations"
down_revision: Union[str, None] = "010_decision_cases"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_CASE_COLUMNS = {
    "visibility": sa.Column("visibility", sa.String(24), nullable=False, server_default="private"),
    "department": sa.Column("department", sa.String(100), nullable=True),
    "amount": sa.Column("amount", sa.Float(), nullable=True),
    "currency": sa.Column("currency", sa.String(8), nullable=False, server_default="CNY"),
    "cost_budget_amount": sa.Column("cost_budget_amount", sa.Float(), nullable=True),
    "cost_amount": sa.Column("cost_amount", sa.Float(), nullable=False, server_default="0"),
    "token_usage_json": sa.Column("token_usage_json", sa.Text(), nullable=False, server_default="{}"),
    "source_event_id": sa.Column("source_event_id", sa.String(128), nullable=True),
    "source_channel": sa.Column("source_channel", sa.String(40), nullable=False, server_default="manual"),
    "auto_generated": sa.Column("auto_generated", sa.Boolean(), nullable=False, server_default=sa.false()),
    "approval_chain_json": sa.Column("approval_chain_json", sa.Text(), nullable=False, server_default="[]"),
    "approval_snapshot_json": sa.Column("approval_snapshot_json", sa.Text(), nullable=False, server_default="{}"),
    "current_approval_step": sa.Column("current_approval_step", sa.Integer(), nullable=False, server_default="0"),
    "execution_adapter": sa.Column("execution_adapter", sa.String(80), nullable=True),
    "execution_payload_json": sa.Column("execution_payload_json", sa.Text(), nullable=False, server_default="{}"),
    "execution_idempotency_key": sa.Column("execution_idempotency_key", sa.String(128), nullable=True),
    "execution_status": sa.Column("execution_status", sa.String(24), nullable=True),
    "execution_attempts": sa.Column("execution_attempts", sa.Integer(), nullable=False, server_default="0"),
    "execution_receipt_json": sa.Column("execution_receipt_json", sa.Text(), nullable=False, server_default="{}"),
    "execution_last_error": sa.Column("execution_last_error", sa.Text(), nullable=True),
    "execution_next_retry_at": sa.Column("execution_next_retry_at", sa.DateTime(), nullable=True),
    "compensation_receipt_json": sa.Column("compensation_receipt_json", sa.Text(), nullable=False, server_default="{}"),
    "compensated_at": sa.Column("compensated_at", sa.DateTime(), nullable=True),
    "sla_last_notified_at": sa.Column("sla_last_notified_at", sa.DateTime(), nullable=True),
    "sla_escalation_level": sa.Column("sla_escalation_level", sa.Integer(), nullable=False, server_default="0"),
    "version": sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
}


_CASE_INDEXES = {
    "ix_decision_cases_visibility": ["visibility"],
    "ix_decision_cases_department": ["department"],
    "ix_decision_cases_source_event_id": ["source_event_id"],
    "ix_decision_cases_source_channel": ["source_channel"],
    "ix_decision_cases_execution_adapter": ["execution_adapter"],
    "ix_decision_cases_execution_status": ["execution_status"],
    "ix_decision_cases_execution_next_retry_at": ["execution_next_retry_at"],
}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing = {column["name"] for column in inspector.get_columns("decision_cases")}
    for name, column in _CASE_COLUMNS.items():
        if name not in existing:
            op.add_column("decision_cases", column)

    existing_indexes = {
        item["name"] for item in sa.inspect(bind).get_indexes("decision_cases")
    }
    for name, columns in _CASE_INDEXES.items():
        if name not in existing_indexes:
            op.create_index(name, "decision_cases", columns, unique=False)
    if "ix_decision_cases_execution_idempotency_key" not in existing_indexes:
        op.create_index(
            "ix_decision_cases_execution_idempotency_key",
            "decision_cases",
            ["execution_idempotency_key"],
            unique=True,
        )

    Base.metadata.create_all(
        bind=bind,
        tables=[
            Base.metadata.tables["decision_events"],
            Base.metadata.tables["decision_approvals"],
            Base.metadata.tables["decision_shares"],
            Base.metadata.tables["workflow_tasks"],
        ],
    )


def downgrade() -> None:
    for table in ("workflow_tasks", "decision_shares", "decision_approvals", "decision_events"):
        op.drop_table(table)

    op.drop_index("ix_decision_cases_execution_idempotency_key", table_name="decision_cases")
    for name in reversed(list(_CASE_INDEXES)):
        op.drop_index(name, table_name="decision_cases")
    for name in reversed(list(_CASE_COLUMNS)):
        op.drop_column("decision_cases", name)
