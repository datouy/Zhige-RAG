"""Persistent digital-employee collaboration DAG endpoints."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from src.collaboration_runs import (
    CollaborationRunError,
    collaboration_run_metrics,
    collaboration_run_to_dict,
    create_collaboration_run,
    process_collaboration_run,
    set_collaboration_run_status,
)
from src.company_workflow import CompanyWorkflowError, create_company_workflow_run
from src.db.database import SessionLocal, get_db
from src.db.models import CollaborationRun, User
from src.middleware.audit import AuditAction, get_audit_logger
from src.team_auth import require_editor, require_viewer


router = APIRouter()


class CollaborationRunCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    question: str = Field(..., min_length=1, max_length=4000)
    event_summary: str = Field("", max_length=8000)
    decision_type: str = Field("business_event", min_length=1, max_length=80)
    risk_level: Literal["low", "medium", "high", "critical"] = "medium"
    action_mode: Literal["auto", "assisted", "manual", "blocked"] = "assisted"
    employee_ids: List[str] = Field(default_factory=list, max_length=3)
    manager_agent_id: Optional[str] = Field(None, max_length=36)
    assigned_to: Optional[str] = Field(None, max_length=36)
    amount: Optional[float] = Field(None, ge=0)
    cost_budget_amount: Optional[float] = Field(None, ge=0)
    currency: str = Field("CNY", min_length=3, max_length=8)
    visibility: Literal["private", "knowledge_base", "department", "organization"] = "private"
    department: Optional[str] = Field(None, max_length=100)
    source_channel: str = Field("decision_collaboration", max_length=40)
    source_event_id: Optional[str] = Field(None, max_length=128)
    approval_chain: List[Dict[str, Any]] = Field(default_factory=list, max_length=10)
    escalation_chain: List[Dict[str, Any]] = Field(default_factory=list, max_length=20)
    requires_approval: bool = True
    sla_due_at: Optional[datetime] = None
    execution_adapter: Optional[str] = Field(None, max_length=80)
    execution_payload: Dict[str, Any] = Field(default_factory=dict)
    execution_idempotency_key: Optional[str] = Field(None, max_length=128)
    auto_start: bool = True


class CompanyWorkflowRunCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    question: str = Field(..., min_length=1, max_length=4000)
    event_summary: str = Field("", max_length=8000)
    risk_level: Literal["low", "medium", "high", "critical"] = "medium"
    source_event_id: Optional[str] = Field(None, max_length=128)
    requires_approval: bool = True
    auto_start: bool = True


def _run_for_user(db: Session, run_id: str, user: User) -> CollaborationRun:
    run = db.query(CollaborationRun).filter(CollaborationRun.id == run_id).first()
    if run is None:
        raise HTTPException(status_code=404, detail="协作任务不存在")
    if run.user_id != user.id and not getattr(user, "is_admin", False):
        raise HTTPException(status_code=403, detail="无权访问该协作任务")
    return run


def _advance_in_background(run_id: str) -> None:
    with SessionLocal() as db:
        try:
            process_collaboration_run(
                db,
                run_id=run_id,
                worker_id=f"api-background:{run_id}",
            )
        except Exception:  # noqa: BLE001 - worker lease recovery owns retries
            db.rollback()


def _audit(
    db: Session,
    user: User,
    action: AuditAction,
    run_id: str,
    details: Dict[str, Any],
) -> None:
    try:
        get_audit_logger().log(
            action,
            user_id=user.id,
            resource=run_id,
            details=details,
            db=db,
        )
    except Exception:
        pass


@router.post("/api/v1/collaboration-runs", status_code=201, tags=["数字员工协作"])
def api_create_collaboration_run(
    body: CollaborationRunCreate,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    try:
        run = create_collaboration_run(
            db,
            user=current_user,
            title=body.title,
            question=body.question,
            event_summary=body.event_summary,
            decision_type=body.decision_type,
            risk_level=body.risk_level,
            action_mode=body.action_mode,
            employee_ids=body.employee_ids,
            manager_agent_id=body.manager_agent_id,
            assigned_to=body.assigned_to,
            amount=body.amount,
            cost_budget_amount=body.cost_budget_amount,
            currency=body.currency,
            visibility=body.visibility,
            department=body.department,
            source_channel=body.source_channel,
            source_event_id=body.source_event_id,
            approval_chain=body.approval_chain,
            escalation_chain=body.escalation_chain,
            requires_approval=body.requires_approval,
            sla_due_at=body.sla_due_at,
            execution_adapter=body.execution_adapter,
            execution_payload=body.execution_payload,
            execution_idempotency_key=body.execution_idempotency_key,
        )
    except (CollaborationRunError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if body.auto_start:
        background_tasks.add_task(_advance_in_background, run.id)
    _audit(
        db,
        current_user,
        AuditAction.COLLABORATION_RUN_CREATE,
        run.id,
        {
            "employee_ids": body.employee_ids,
            "manager_agent_id": body.manager_agent_id,
            "decision_type": body.decision_type,
            "risk_level": body.risk_level,
        },
    )
    return collaboration_run_to_dict(db, run)


@router.post("/api/v1/company-workflow/runs", status_code=201, tags=["数字员工协作"])
def api_create_company_workflow_run(
    body: CompanyWorkflowRunCreate,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Accept a customer task and build the four-level company DAG."""
    try:
        run = create_company_workflow_run(
            db,
            user=current_user,
            title=body.title,
            question=body.question,
            event_summary=body.event_summary,
            risk_level=body.risk_level,
            source_event_id=body.source_event_id,
            requires_approval=body.requires_approval,
        )
    except (CompanyWorkflowError, CollaborationRunError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if body.auto_start:
        background_tasks.add_task(_advance_in_background, run.id)
    _audit(
        db,
        current_user,
        AuditAction.COLLABORATION_RUN_CREATE,
        run.id,
        {
            "workflow_mode": "company_hierarchy",
            "risk_level": body.risk_level,
            "requires_approval": body.requires_approval,
        },
    )
    return collaboration_run_to_dict(db, run)


@router.get("/api/v1/collaboration-runs", tags=["数字员工协作"])
def api_list_collaboration_runs(
    status: Optional[str] = Query(None, max_length=24),
    limit: int = Query(50, ge=1, le=200),
    current_user: User = Depends(require_viewer),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    query = db.query(CollaborationRun)
    if not getattr(current_user, "is_admin", False):
        query = query.filter(CollaborationRun.user_id == current_user.id)
    if status:
        query = query.filter(CollaborationRun.status == status.strip().lower())
    rows = query.order_by(CollaborationRun.created_at.desc()).limit(limit).all()
    return {
        "items": [collaboration_run_to_dict(db, row) for row in rows],
        "total": len(rows),
    }


@router.get("/api/v1/collaboration-runs/metrics/summary", tags=["数字员工协作"])
def api_collaboration_run_metrics(
    days: int = Query(30, ge=1, le=365),
    current_user: User = Depends(require_viewer),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    return collaboration_run_metrics(
        db,
        user_id=None if getattr(current_user, "is_admin", False) else current_user.id,
        days=days,
    )


@router.get("/api/v1/collaboration-runs/{run_id}", tags=["数字员工协作"])
def api_get_collaboration_run(
    run_id: str,
    current_user: User = Depends(require_viewer),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    return collaboration_run_to_dict(db, _run_for_user(db, run_id, current_user))


@router.post("/api/v1/collaboration-runs/{run_id}/{action}", tags=["数字员工协作"])
def api_control_collaboration_run(
    run_id: str,
    action: Literal["start", "pause", "resume", "retry", "cancel"],
    background_tasks: BackgroundTasks,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    run = _run_for_user(db, run_id, current_user)
    try:
        run = set_collaboration_run_status(db, run_id=run.id, action=action)
    except CollaborationRunError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if action in {"start", "resume", "retry"}:
        background_tasks.add_task(_advance_in_background, run.id)
    _audit(
        db,
        current_user,
        AuditAction.COLLABORATION_RUN_CONTROL,
        run.id,
        {"action": action, "status": run.status},
    )
    return collaboration_run_to_dict(db, run)


@router.get("/api/v1/collaboration-runs/{run_id}/events/stream", tags=["数字员工协作"])
async def api_stream_collaboration_run(
    run_id: str,
    current_user: User = Depends(require_viewer),
) -> StreamingResponse:
    with SessionLocal() as db:
        _run_for_user(db, run_id, current_user)

    async def events():
        terminal = {"succeeded", "failed", "cancelled"}
        for _ in range(300):
            with SessionLocal() as db:
                row = db.query(CollaborationRun).filter(CollaborationRun.id == run_id).first()
                if row is None:
                    payload = {"event": "error", "detail": "协作任务不存在"}
                    yield f"event: error\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                    return
                snapshot = collaboration_run_to_dict(db, row)
                yield (
                    "event: progress\n"
                    f"data: {json.dumps(snapshot, ensure_ascii=False, default=str)}\n\n"
                )
                if row.status in terminal:
                    return
            await asyncio.sleep(1)
        yield "event: timeout\ndata: {}\n\n"

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


__all__ = ["router"]
