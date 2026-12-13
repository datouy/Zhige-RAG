"""Knowledge-driven decision cases with review and outcome capture."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from src.db.database import get_db
from src.db.models import DecisionCase, SavedAgent, User
from src.decision_cases import (
    ACTION_MODES,
    RISK_LEVELS,
    DecisionCaseError,
    create_decision_case,
    decision_case_summary,
    decision_case_to_dict,
    get_visible_decision_case,
    record_decision_outcome,
    review_decision_case,
    visible_decision_cases,
)
from src.kb_service import KBError, get_accessible_kb
from src.middleware.audit import AuditAction, get_audit_logger
from src.team_auth import require_editor


router = APIRouter()


class DecisionCaseCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    decision_type: str = Field(..., min_length=1, max_length=80)
    question: str = Field(..., min_length=1, max_length=4000)
    risk_level: Literal["low", "medium", "high", "critical"] = "medium"
    action_mode: Literal["auto", "assisted", "manual", "blocked"] = "assisted"
    event_summary: str = Field("", max_length=8000)
    impact: Optional[str] = Field(None, max_length=4000)
    kb_id: Optional[str] = Field(None, max_length=36)
    agent_id: Optional[str] = Field(None, max_length=36)
    assigned_to: Optional[str] = Field(None, max_length=36)
    evidence: List[Dict[str, Any]] = Field(default_factory=list, max_length=100)
    options: List[Dict[str, Any]] = Field(default_factory=list, max_length=20)
    recommendation: Optional[str] = Field(None, max_length=8000)
    decision_basis: Optional[str] = Field(None, max_length=8000)
    requires_approval: bool = True
    sla_due_at: Optional[datetime] = None


class DecisionReviewBody(BaseModel):
    action: Literal["approve", "reject"]
    note: Optional[str] = Field(None, max_length=4000)


class DecisionOutcomeBody(BaseModel):
    outcome_status: Literal["succeeded", "failed", "reverted", "inconclusive"]
    summary: str = Field(..., min_length=1, max_length=8000)
    metrics: Dict[str, Any] = Field(default_factory=dict)


def _audit(db: Session, user: User, action: AuditAction, case_id: str, details: Dict[str, Any]) -> None:
    try:
        get_audit_logger().log(
            action,
            user_id=user.id,
            resource=case_id,
            details=details,
            db=db,
        )
    except Exception:
        # Audit failures must not make an otherwise committed decision unreachable.
        pass


def _validate_links(db: Session, user: User, body: DecisionCaseCreate) -> None:
    if body.kb_id:
        try:
            get_accessible_kb(db, user, body.kb_id, "editor")
        except KBError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    if body.agent_id:
        agent = (
            db.query(SavedAgent)
            .filter(SavedAgent.id == body.agent_id, SavedAgent.user_id == user.id)
            .first()
        )
        if agent is None:
            raise HTTPException(status_code=400, detail="Agent 不存在或无权访问")
    if body.assigned_to:
        owner = (
            db.query(User)
            .filter(User.id == body.assigned_to, User.is_active.is_(True))
            .first()
        )
        if owner is None:
            raise HTTPException(status_code=400, detail="决策负责人不存在或已停用")


@router.post("/api/v1/decision-cases", status_code=201, tags=["决策闭环"])
def api_create_decision_case(
    body: DecisionCaseCreate,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    _validate_links(db, current_user, body)
    try:
        row = create_decision_case(
            db,
            created_by=current_user.id,
            assigned_to=body.assigned_to,
            kb_id=body.kb_id,
            agent_id=body.agent_id,
            title=body.title,
            decision_type=body.decision_type,
            question=body.question,
            event_summary=body.event_summary,
            risk_level=body.risk_level,
            action_mode=body.action_mode,
            impact=body.impact,
            evidence=body.evidence,
            options=body.options,
            recommendation=body.recommendation,
            decision_basis=body.decision_basis,
            requires_approval=body.requires_approval,
            sla_due_at=body.sla_due_at,
        )
    except DecisionCaseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _audit(
        db,
        current_user,
        AuditAction.DECISION_CASE_CREATE,
        row.id,
        {"decision_type": row.decision_type, "risk_level": row.risk_level},
    )
    return decision_case_to_dict(row)


@router.get("/api/v1/decision-cases/summary", tags=["决策闭环"])
def api_decision_case_summary(
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    rows = visible_decision_cases(db, current_user).all()
    return decision_case_summary(rows)


@router.get("/api/v1/decision-cases", tags=["决策闭环"])
def api_list_decision_cases(
    status: Optional[str] = Query(None),
    risk_level: Optional[str] = Query(None),
    action_mode: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    query = visible_decision_cases(db, current_user)
    if status:
        query = query.filter_by(status=status.strip().lower())
    if risk_level:
        normalized = risk_level.strip().lower()
        if normalized not in RISK_LEVELS:
            raise HTTPException(status_code=400, detail=f"无效风险等级: {normalized}")
        query = query.filter_by(risk_level=normalized)
    if action_mode:
        normalized = action_mode.strip().lower()
        if normalized not in ACTION_MODES:
            raise HTTPException(status_code=400, detail=f"无效执行方式: {normalized}")
        query = query.filter_by(action_mode=normalized)
    rows = query.order_by(
        DecisionCase.updated_at.desc(), DecisionCase.created_at.desc()
    ).limit(limit).all()
    return {
        "items": [decision_case_to_dict(row) for row in rows],
        "total": len(rows),
    }


@router.get("/api/v1/decision-cases/{case_id}", tags=["决策闭环"])
def api_get_decision_case(
    case_id: str,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    try:
        row = get_visible_decision_case(db, current_user, case_id)
    except DecisionCaseError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return decision_case_to_dict(row)


@router.post("/api/v1/decision-cases/{case_id}/review", tags=["决策闭环"])
def api_review_decision_case(
    case_id: str,
    body: DecisionReviewBody,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    try:
        row = get_visible_decision_case(db, current_user, case_id)
        row = review_decision_case(
            db,
            row=row,
            reviewer=current_user,
            action=body.action,
            note=body.note,
        )
    except DecisionCaseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _audit(
        db,
        current_user,
        AuditAction.DECISION_CASE_REVIEW,
        row.id,
        {"action": body.action, "risk_level": row.risk_level},
    )
    return decision_case_to_dict(row)


@router.post("/api/v1/decision-cases/{case_id}/outcome", tags=["决策闭环"])
def api_record_decision_outcome(
    case_id: str,
    body: DecisionOutcomeBody,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    try:
        row = get_visible_decision_case(db, current_user, case_id)
        row = record_decision_outcome(
            db,
            row=row,
            outcome_status=body.outcome_status,
            summary=body.summary,
            metrics=body.metrics,
        )
    except DecisionCaseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _audit(
        db,
        current_user,
        AuditAction.DECISION_CASE_OUTCOME,
        row.id,
        {"outcome_status": row.outcome_status, "metrics": body.metrics},
    )
    return decision_case_to_dict(row)


__all__ = [
    "DecisionCaseCreate",
    "DecisionOutcomeBody",
    "DecisionReviewBody",
    "router",
]
