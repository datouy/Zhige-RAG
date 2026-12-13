"""Link digital-employee runs and snapshot per-employee policies.

Revision ID: 014_digital_employee_job_policies
Revises: 013_ingest_job_state
Create Date: 2026-12-13
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "014_digital_employee_job_policies"
down_revision: Union[str, None] = "013_ingest_job_state"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _add_columns(table: str, columns: dict[str, sa.Column]) -> None:
    inspector = sa.inspect(op.get_bind())
    existing = {column["name"] for column in inspector.get_columns(table)}
    for name, column in columns.items():
        if name not in existing:
            op.add_column(table, column)


def _add_indexes(table: str, indexes: dict[str, list[str]]) -> None:
    inspector = sa.inspect(op.get_bind())
    existing = {index["name"] for index in inspector.get_indexes(table)}
    for name, columns in indexes.items():
        if name not in existing:
            op.create_index(name, table, columns, unique=False)


def upgrade() -> None:
    _add_columns(
        "decision_cases",
        {
            "sla_snapshot_json": sa.Column(
                "sla_snapshot_json", sa.Text(), nullable=False, server_default="{}"
            ),
            "escalation_snapshot_json": sa.Column(
                "escalation_snapshot_json", sa.Text(), nullable=False, server_default="[]"
            ),
        },
    )
    _add_columns(
        "agent_runs",
        {"case_id": sa.Column("case_id", sa.String(36), nullable=True)},
    )
    _add_columns(
        "agent_delegations",
        {"run_id": sa.Column("run_id", sa.String(36), nullable=True)},
    )
    _add_indexes(
        "agent_runs",
        {
            "ix_agent_runs_case_id": ["case_id"],
            "ix_agent_run_case_started": ["case_id", "started_at"],
        },
    )
    _add_indexes(
        "agent_delegations",
        {"ix_agent_delegations_run_id": ["run_id"]},
    )


def downgrade() -> None:
    op.drop_index("ix_agent_delegations_run_id", table_name="agent_delegations")
    op.drop_index("ix_agent_run_case_started", table_name="agent_runs")
    op.drop_index("ix_agent_runs_case_id", table_name="agent_runs")
    op.drop_column("agent_delegations", "run_id")
    op.drop_column("agent_runs", "case_id")
    op.drop_column("decision_cases", "escalation_snapshot_json")
    op.drop_column("decision_cases", "sla_snapshot_json")
