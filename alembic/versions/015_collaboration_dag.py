"""Add durable multi-employee collaboration DAGs.

Revision ID: 015_collaboration_dag
Revises: 014_digital_employee_job_policies
Create Date: 2026-12-14
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "015_collaboration_dag"
down_revision: Union[str, None] = "014_digital_employee_job_policies"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "collaboration_runs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), nullable=False),
        sa.Column("assigned_to", sa.String(36), nullable=True),
        sa.Column("case_id", sa.String(36), nullable=True),
        sa.Column("manager_agent_id", sa.String(36), nullable=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("event_summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("decision_type", sa.String(80), nullable=False),
        sa.Column("risk_level", sa.String(20), nullable=False, server_default="medium"),
        sa.Column("action_mode", sa.String(20), nullable=False, server_default="assisted"),
        sa.Column("source_channel", sa.String(40), nullable=False, server_default="workflow_dag"),
        sa.Column("source_event_id", sa.String(128), nullable=True),
        sa.Column("status", sa.String(24), nullable=False, server_default="pending"),
        sa.Column("stage", sa.String(80), nullable=False, server_default="queued"),
        sa.Column("progress", sa.Float(), nullable=False, server_default="0"),
        sa.Column("employee_ids_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("input_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("output_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("conflicts_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("error_code", sa.String(80), nullable=True),
        sa.Column("error_summary", sa.Text(), nullable=True),
        sa.Column("lease_owner", sa.String(160), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
    )
    for name, columns in {
        "ix_collaboration_runs_user_id": ["user_id"],
        "ix_collaboration_runs_assigned_to": ["assigned_to"],
        "ix_collaboration_runs_manager_agent_id": ["manager_agent_id"],
        "ix_collaboration_runs_decision_type": ["decision_type"],
        "ix_collaboration_runs_risk_level": ["risk_level"],
        "ix_collaboration_runs_source_event_id": ["source_event_id"],
        "ix_collaboration_runs_status": ["status"],
        "ix_collaboration_runs_lease_owner": ["lease_owner"],
        "ix_collaboration_runs_lease_expires_at": ["lease_expires_at"],
        "ix_collaboration_runs_created_at": ["created_at"],
        "ix_collaboration_run_status_updated": ["status", "updated_at"],
        "ix_collaboration_run_owner_created": ["user_id", "created_at"],
    }.items():
        op.create_index(name, "collaboration_runs", columns, unique=False)
    op.create_index(
        "ix_collaboration_runs_case_id",
        "collaboration_runs",
        ["case_id"],
        unique=True,
    )

    op.create_table(
        "collaboration_tasks",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("run_id", sa.String(36), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("agent_id", sa.String(36), nullable=False),
        sa.Column("task", sa.Text(), nullable=False),
        sa.Column("dependencies_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("status", sa.String(24), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="2"),
        sa.Column("delegation_id", sa.String(36), nullable=True),
        sa.Column("agent_run_id", sa.String(36), nullable=True),
        sa.Column("output_text", sa.Text(), nullable=True),
        sa.Column("evidence_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("error_summary", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint(
            "run_id", "position", name="uq_collaboration_task_run_position"
        ),
    )
    for name, columns in {
        "ix_collaboration_tasks_run_id": ["run_id"],
        "ix_collaboration_tasks_agent_id": ["agent_id"],
        "ix_collaboration_tasks_status": ["status"],
        "ix_collaboration_tasks_delegation_id": ["delegation_id"],
        "ix_collaboration_tasks_agent_run_id": ["agent_run_id"],
        "ix_collaboration_task_run_status": ["run_id", "status"],
    }.items():
        op.create_index(name, "collaboration_tasks", columns, unique=False)


def downgrade() -> None:
    op.drop_table("collaboration_tasks")
    op.drop_table("collaboration_runs")
