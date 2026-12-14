"""Knowledge-driven decision cases, approvals and business execution."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from src.agent_runs import (
    AgentPolicyError,
    agent_escalation_chain,
    enforce_agent_request_policy,
    enforce_digital_employee_policy,
    fail_running_runs_for_trigger,
    link_agent_runs_to_case,
    resolve_agent_sla,
    run_usage_summary,
)
from src.db.database import get_db
from src.db.models import (
    AgentDelegation,
    AgentRun,
    DecisionCase,
    DecisionShare,
    SavedAgent,
    User,
    WorkflowTask,
)
from src.decision_auto import create_decision_from_event
from src.decision_cases import (
    ACTION_MODES,
    RISK_LEVELS,
    VISIBILITY_SCOPES,
    DecisionCaseError,
    add_decision_share,
    create_decision_case,
    decision_case_events,
    decision_case_summary,
    decision_case_to_dict,
    decision_quality_metrics,
    get_visible_decision_case,
    record_decision_outcome,
    remove_decision_share,
    resubmit_decision_case,
    review_decision_case,
    update_decision_case,
    visible_decision_cases,
)
from src.decision_execution import (
    DecisionExecutionError,
    compensate_decision_case,
    configured_adapter_names,
    decision_action_proposal,
    execute_decision_case,
    preflight_decision_case,
)
from src.kb_service import KBError, get_accessible_kb
from src.middleware.audit import AuditAction, get_audit_logger
from src.team_auth import require_admin_user, require_editor, require_viewer
from src.utils import utcnow
from src.workflow_engine import enqueue_task, task_to_dict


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
    visibility: Literal["private", "knowledge_base", "department", "organization"] = "private"
    department: Optional[str] = Field(None, max_length=100)
    amount: Optional[float] = Field(None, ge=0)
    cost_budget_amount: Optional[float] = Field(None, ge=0)
    currency: str = Field("CNY", min_length=3, max_length=8)
    approval_chain: List[Dict[str, Any]] = Field(default_factory=list, max_length=10)
    escalation_chain: List[Dict[str, Any]] = Field(default_factory=list, max_length=20)
    source_event_id: Optional[str] = Field(None, max_length=128)
    source_channel: str = Field("manual", max_length=40)
    execution_adapter: Optional[str] = Field(None, max_length=80)
    execution_payload: Dict[str, Any] = Field(default_factory=dict)
    execution_idempotency_key: Optional[str] = Field(None, max_length=128)


class DecisionEventIntake(BaseModel):
    source_event_id: str = Field(..., min_length=1, max_length=128)
    title: Optional[str] = Field(None, max_length=200)
    decision_type: str = Field("business_event", max_length=80)
    question: str = Field(..., min_length=1, max_length=4000)
    event_summary: str = Field("", max_length=8000)
    impact: Optional[str] = Field(None, max_length=4000)
    kb_id: Optional[str] = Field(None, max_length=36)
    agent_id: Optional[str] = Field(None, max_length=36)
    collaboration_agent_ids: List[str] = Field(default_factory=list, max_length=3)
    assigned_to: Optional[str] = Field(None, max_length=36)
    risk_level: Optional[Literal["low", "medium", "high", "critical"]] = None
    action_mode: Literal["auto", "assisted", "manual", "blocked"] = "assisted"
    requires_approval: bool = True
    sla_due_at: Optional[datetime] = None
    visibility: Optional[Literal["private", "knowledge_base", "department", "organization"]] = None
    department: Optional[str] = Field(None, max_length=100)
    amount: Optional[float] = Field(None, ge=0)
    cost_budget_amount: Optional[float] = Field(None, ge=0)
    currency: str = Field("CNY", min_length=3, max_length=8)
    approval_chain: List[Dict[str, Any]] = Field(default_factory=list, max_length=10)
    escalation_chain: List[Dict[str, Any]] = Field(default_factory=list, max_length=20)
    source_channel: str = Field("event_api", max_length=40)
    top_k: int = Field(8, ge=1, le=30)
    execution_adapter: Optional[str] = Field(None, max_length=80)
    execution_payload: Dict[str, Any] = Field(default_factory=dict)
    idempotency_key: Optional[str] = Field(None, max_length=128)


class DecisionUpdateBody(BaseModel):
    title: Optional[str] = Field(None, min_length=1, max_length=200)
    question: Optional[str] = Field(None, min_length=1, max_length=4000)
    event_summary: Optional[str] = Field(None, max_length=8000)
    impact: Optional[str] = Field(None, max_length=4000)
    risk_level: Optional[Literal["low", "medium", "high", "critical"]] = None
    action_mode: Optional[Literal["auto", "assisted", "manual", "blocked"]] = None
    evidence: Optional[List[Dict[str, Any]]] = Field(None, max_length=100)
    options: Optional[List[Dict[str, Any]]] = Field(None, max_length=20)
    recommendation: Optional[str] = Field(None, max_length=8000)
    decision_basis: Optional[str] = Field(None, max_length=8000)
    sla_due_at: Optional[datetime] = None
    amount: Optional[float] = Field(None, ge=0)
    cost_budget_amount: Optional[float] = Field(None, ge=0)
    currency: Optional[str] = Field(None, min_length=3, max_length=8)
    execution_adapter: Optional[str] = Field(None, max_length=80)
    execution_payload: Optional[Dict[str, Any]] = None
    note: str = Field("", max_length=500)


class DecisionReviewBody(BaseModel):
    action: Literal["approve", "reject", "request_changes"]
    note: Optional[str] = Field(None, max_length=4000)
    acting_for: Optional[str] = Field(None, max_length=36)


class DecisionResubmitBody(BaseModel):
    note: str = Field("", max_length=500)


class DecisionOutcomeBody(BaseModel):
    outcome_status: Literal["succeeded", "failed", "reverted", "inconclusive"]
    summary: str = Field(..., min_length=1, max_length=8000)
    metrics: Dict[str, Any] = Field(default_factory=dict)


class DecisionExecuteBody(BaseModel):
    adapter: Optional[str] = Field(None, max_length=80)
    payload: Dict[str, Any] = Field(default_factory=dict)
    idempotency_key: Optional[str] = Field(None, max_length=128)
    async_execute: bool = False


class DecisionCompensateBody(BaseModel):
    reason: str = Field(..., min_length=1, max_length=4000)
    async_execute: bool = False


class DecisionShareBody(BaseModel):
    subject_type: Literal["user", "department"]
    subject_id: str = Field(..., min_length=1, max_length=100)
    access: Literal["viewer", "editor"] = "viewer"


def _audit(db: Session, user: User, action: AuditAction, case_id: str, details: Dict[str, Any]) -> None:
    try:
        get_audit_logger().log(
            action, user_id=user.id, resource=case_id, details=details, db=db
        )
    except Exception:
        pass


def _validate_links(
    db: Session,
    user: User,
    *,
    kb_id: Optional[str],
    agent_id: Optional[str],
    assigned_to: Optional[str],
) -> None:
    if kb_id:
        try:
            get_accessible_kb(db, user, kb_id, "viewer")
        except KBError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    if agent_id:
        agent = db.query(SavedAgent).filter(SavedAgent.id == agent_id).first()
        if agent is None or (
            agent.user_id != user.id
            and agent.department != (user.department or "")
            and not getattr(user, "is_admin", False)
        ):
            raise HTTPException(status_code=400, detail="Agent 不存在或无权访问")
    if assigned_to:
        owner = db.query(User).filter(User.id == assigned_to, User.is_active.is_(True)).first()
        if owner is None:
            raise HTTPException(status_code=400, detail="决策负责人不存在或已停用")


def _queue_after_approval(db: Session, row: DecisionCase, user: User) -> None:
    message = {
        "event": "decision.approved",
        "message": "决策案例已批准",
        "case_id": row.id,
        "title": row.title,
        "assigned_to": row.assigned_to,
        "action_mode": row.action_mode,
    }
    enqueue_task(
        db,
        task_type="decision.notify",
        payload=message,
        dedupe_key=f"decision.notify:{row.id}:approved",
        commit=False,
    )
    if row.action_mode == "auto" and (row.execution_adapter or configured_adapter_names()):
        enqueue_task(
            db,
            task_type="decision.execute",
            payload={"case_id": row.id, "actor_id": user.id, "adapter": row.execution_adapter},
            dedupe_key=f"decision.execute:{row.id}",
            max_attempts=5,
            priority=5,
            commit=False,
        )
    db.commit()


@router.post("/api/v1/decision-cases", status_code=201, tags=["决策闭环"])
def api_create_decision_case(
    body: DecisionCaseCreate,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    _validate_links(
        db, current_user, kb_id=body.kb_id, agent_id=body.agent_id, assigned_to=body.assigned_to
    )
    try:
        agent = (
            db.query(SavedAgent).filter(SavedAgent.id == body.agent_id).first()
            if body.agent_id
            else None
        )
        escalation_chain = body.escalation_chain
        if agent is not None:
            enforce_digital_employee_policy(agent, current_user)
            enforce_agent_request_policy(
                agent,
                decision_type=body.decision_type,
                amount=body.amount,
                action_mode=body.action_mode,
                source_channel=body.source_channel,
            )
            if not escalation_chain:
                escalation_chain = agent_escalation_chain(agent)
        sla_due_at, sla_snapshot = resolve_agent_sla(
            agent,
            risk_level=body.risk_level,
            requested_due_at=body.sla_due_at,
        )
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
            sla_due_at=sla_due_at,
            visibility=body.visibility,
            department=body.department or current_user.department,
            amount=body.amount,
            currency=body.currency,
            cost_budget_amount=body.cost_budget_amount,
            approval_chain=body.approval_chain,
            sla_snapshot=sla_snapshot,
            escalation_chain=escalation_chain,
            source_event_id=body.source_event_id,
            source_channel=body.source_channel,
            execution_adapter=body.execution_adapter,
            execution_payload=body.execution_payload,
            execution_idempotency_key=body.execution_idempotency_key,
        )
    except (DecisionCaseError, AgentPolicyError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _audit(
        db,
        current_user,
        AuditAction.DECISION_CASE_CREATE,
        row.id,
        {"decision_type": row.decision_type, "risk_level": row.risk_level},
    )
    if row.status == "approved":
        _queue_after_approval(db, row, current_user)
    return decision_case_to_dict(row, db=db, include_events=True)


@router.post("/api/v1/decision-cases/intake", status_code=201, tags=["决策闭环"])
def api_intake_decision_event(
    body: DecisionEventIntake,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    _validate_links(
        db, current_user, kb_id=body.kb_id, agent_id=body.agent_id, assigned_to=body.assigned_to
    )
    try:
        if body.collaboration_agent_ids:
            from src.agent_orchestration import collaborate_on_decision

            result = collaborate_on_decision(
                db,
                user=current_user,
                question=body.question,
                event_summary=body.event_summary,
                amount=body.amount,
                decision_type=body.decision_type,
                action_mode=body.action_mode,
                source_channel=body.source_channel,
                trigger_ref=body.source_event_id,
                explicit_agent_ids=body.collaboration_agent_ids,
            )
            draft = result.draft
            selected_agent_id = (
                body.agent_id
                or (result.delegations[0].from_agent_id if result.delegations else None)
            )
            selected_agent = (
                db.query(SavedAgent).filter(SavedAgent.id == selected_agent_id).first()
                if selected_agent_id
                else None
            )
            case_kb_id = body.kb_id or (selected_agent.kb_id if selected_agent else None)
            risk_level = body.risk_level or draft.risk_level
            usage = run_usage_summary(db, result.run_ids)
            ranked_slas = []
            member_ids = {
                str(item.to_agent_id)
                for item in result.delegations
                if item.to_agent_id
            }
            if selected_agent_id:
                member_ids.add(str(selected_agent_id))
            for member_id in member_ids:
                member = db.query(SavedAgent).filter(SavedAgent.id == member_id).first()
                if member is None:
                    continue
                member_due, member_snapshot = resolve_agent_sla(
                    member,
                    risk_level=risk_level,
                    requested_due_at=body.sla_due_at,
                )
                member_snapshot["employee_name"] = member.name
                ranked_slas.append((member_due, member_snapshot))
            if ranked_slas:
                sla_due_at = min(item[0] for item in ranked_slas)
                sla_snapshot = {
                    "source": "employee_collaboration",
                    "risk_level": risk_level,
                    "due_at": sla_due_at.isoformat(),
                    "members": [item[1] for item in ranked_slas],
                }
            else:
                sla_due_at, sla_snapshot = resolve_agent_sla(
                    None,
                    risk_level=risk_level,
                    requested_due_at=body.sla_due_at,
                )
            action_mode = body.action_mode
            if (
                body.cost_budget_amount is not None
                and float(body.cost_budget_amount) > 0
                and float(usage["cost_amount"]) > float(body.cost_budget_amount)
            ):
                risk_level = "high"
                action_mode = "manual"
            escalation_chain = body.escalation_chain or agent_escalation_chain(selected_agent)
            row = create_decision_case(
                db,
                created_by=current_user.id,
                # The orchestrator always names a human owner for the final
                # decision.  Persist it even when the caller did not explicitly
                # set assigned_to, otherwise the case is orphaned from the
                # collaboration result.
                assigned_to=body.assigned_to or result.final_owner,
                kb_id=case_kb_id,
                agent_id=selected_agent_id,
                title=body.title or body.event_summary[:200] or "协作业务决策",
                decision_type=body.decision_type,
                question=body.question,
                event_summary=body.event_summary,
                risk_level=risk_level,
                action_mode=action_mode,
                impact=body.impact,
                evidence=draft.evidence,
                options=draft.options,
                recommendation=draft.recommendation,
                decision_basis=draft.decision_basis,
                requires_approval=body.requires_approval,
                sla_due_at=sla_due_at,
                visibility=body.visibility or ("knowledge_base" if case_kb_id else "private"),
                department=body.department or current_user.department,
                amount=body.amount,
                currency=body.currency,
                cost_budget_amount=body.cost_budget_amount,
                cost_amount=float(usage["cost_amount"]),
                token_usage={
                    "input_tokens": usage["input_tokens"],
                    "output_tokens": usage["output_tokens"],
                    "total_tokens": usage["total_tokens"],
                },
                approval_chain=body.approval_chain,
                sla_snapshot=sla_snapshot,
                escalation_chain=escalation_chain,
                source_event_id=body.source_event_id,
                source_channel=body.source_channel,
                auto_generated=True,
                execution_adapter=body.execution_adapter,
                execution_payload=body.execution_payload,
                execution_idempotency_key=body.idempotency_key,
            )
            link_agent_runs_to_case(
                db,
                run_ids=result.run_ids,
                case_id=row.id,
            )
        else:
            payload = body.model_dump()
            payload["risk_level"] = body.risk_level
            payload["visibility"] = body.visibility
            row = create_decision_from_event(db, user=current_user, body=payload)
    except (DecisionCaseError, AgentPolicyError, ValueError) as exc:
        for trigger_type in ("decision_intake", "decision_collaboration"):
            try:
                fail_running_runs_for_trigger(
                    db,
                    trigger_type=trigger_type,
                    trigger_ref=body.source_event_id,
                    error_code="decision_intake_rejected",
                    error_summary=str(exc),
                )
            except Exception:  # noqa: BLE001 - original request error takes precedence
                db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        for trigger_type in ("decision_intake", "decision_collaboration"):
            try:
                fail_running_runs_for_trigger(
                    db,
                    trigger_type=trigger_type,
                    trigger_ref=body.source_event_id,
                    error_code="decision_intake_failed",
                    error_summary=f"{type(exc).__name__}: {exc}",
                )
            except Exception:  # noqa: BLE001 - preserve the original failure
                db.rollback()
        raise HTTPException(status_code=503, detail="事件已收到，但决策生成失败，请稍后重试") from exc
    _audit(
        db,
        current_user,
        AuditAction.DECISION_CASE_CREATE,
        row.id,
        {"source": "event_intake", "auto_generated": row.auto_generated, "event_id": row.source_event_id},
    )
    if row.status == "approved":
        _queue_after_approval(db, row, current_user)
    return decision_case_to_dict(row, db=db, include_events=True)


@router.get("/api/v1/decision-cases/summary", tags=["决策闭环"])
def api_decision_case_summary(
    current_user: User = Depends(require_viewer),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    return decision_case_summary(visible_decision_cases(db, current_user).all())


@router.get("/api/v1/decision-cases/metrics", tags=["决策质量"])
def api_decision_quality_metrics(
    current_user: User = Depends(require_viewer),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    return decision_quality_metrics(visible_decision_cases(db, current_user).all())


@router.get("/api/v1/decision-cases", tags=["决策闭环"])
def api_list_decision_cases(
    status: Optional[str] = Query(None),
    risk_level: Optional[str] = Query(None),
    action_mode: Optional[str] = Query(None),
    visibility: Optional[str] = Query(None),
    overdue_only: bool = Query(False),
    limit: int = Query(50, ge=1, le=200),
    current_user: User = Depends(require_viewer),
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
    if visibility:
        normalized = visibility.strip().lower()
        if normalized not in VISIBILITY_SCOPES:
            raise HTTPException(status_code=400, detail=f"无效可见范围: {normalized}")
        query = query.filter_by(visibility=normalized)
    if overdue_only:
        query = query.filter(
            DecisionCase.sla_due_at.isnot(None),
            DecisionCase.sla_due_at <= utcnow(),
        )
    rows = query.order_by(
        DecisionCase.updated_at.desc(), DecisionCase.created_at.desc()
    ).limit(limit).all()
    return {"items": [decision_case_to_dict(row) for row in rows], "total": len(rows)}


@router.get("/api/v1/decision-cases/{case_id}", tags=["决策闭环"])
def api_get_decision_case(
    case_id: str,
    current_user: User = Depends(require_viewer),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    try:
        row = get_visible_decision_case(db, current_user, case_id)
    except DecisionCaseError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    payload = decision_case_to_dict(row, db=db, include_events=True)
    shares = db.query(DecisionShare).filter(DecisionShare.case_id == row.id).all()
    payload["shares"] = [
        {
            "id": item.id,
            "subject_type": item.subject_type,
            "subject_id": item.subject_id,
            "access": item.access,
            "created_at": item.created_at.isoformat() if item.created_at else None,
        }
        for item in shares
    ]
    # Expose the durable collaboration trace on the case detail.  Delegations
    # are linked through their AgentRun, so query only the runs attached to this
    # case and keep the employee names alongside the stored task/output.
    runs = db.query(AgentRun).filter(AgentRun.case_id == row.id).all()
    run_ids = [item.id for item in runs]
    delegations = (
        db.query(AgentDelegation)
        .filter(AgentDelegation.run_id.in_(run_ids))
        .order_by(AgentDelegation.created_at.asc())
        .all()
        if run_ids
        else []
    )
    agent_ids = {
        str(value)
        for item in delegations
        for value in (item.from_agent_id, item.to_agent_id)
        if value
    }
    agent_names = {
        item.id: item.name
        for item in db.query(SavedAgent).filter(SavedAgent.id.in_(agent_ids)).all()
    } if agent_ids else {}
    payload["delegations"] = [
        {
            "id": item.id,
            "from_agent_id": item.from_agent_id,
            "from_agent_name": agent_names.get(item.from_agent_id),
            "to_agent_id": item.to_agent_id,
            "to_agent_name": agent_names.get(item.to_agent_id),
            "department": item.department,
            "task": item.task,
            "status": item.status,
            "run_id": item.run_id,
            "output": item.output_text or "",
            "error_summary": item.error_summary,
            "created_at": item.created_at.isoformat() if item.created_at else None,
            "completed_at": item.completed_at.isoformat() if item.completed_at else None,
        }
        for item in delegations
    ]
    payload["final_owner"] = row.assigned_to or row.created_by
    return payload


@router.patch("/api/v1/decision-cases/{case_id}", tags=["决策闭环"])
def api_update_decision_case(
    case_id: str,
    body: DecisionUpdateBody,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    try:
        row = get_visible_decision_case(db, current_user, case_id)
        changes = body.model_dump(exclude_unset=True)
        note = changes.pop("note", "")
        row = update_decision_case(db, row=row, actor=current_user, changes=changes, note=note)
    except DecisionCaseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return decision_case_to_dict(row, db=db, include_events=True)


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
            acting_for=body.acting_for,
        )
    except DecisionCaseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _audit(
        db,
        current_user,
        AuditAction.DECISION_CASE_REVIEW,
        row.id,
        {"action": body.action, "status": row.status, "step": row.current_approval_step},
    )
    if row.status == "approved":
        _queue_after_approval(db, row, current_user)
    return decision_case_to_dict(row, db=db, include_events=True)


@router.post("/api/v1/decision-cases/{case_id}/resubmit", tags=["决策闭环"])
def api_resubmit_decision_case(
    case_id: str,
    body: DecisionResubmitBody,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    try:
        row = get_visible_decision_case(db, current_user, case_id)
        row = resubmit_decision_case(db, row=row, actor=current_user, note=body.note)
    except DecisionCaseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return decision_case_to_dict(row, db=db, include_events=True)


@router.get("/api/v1/decision-cases/{case_id}/events", tags=["决策事件账本"])
def api_decision_case_events(
    case_id: str,
    limit: int = Query(200, ge=1, le=1000),
    current_user: User = Depends(require_viewer),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    try:
        row = get_visible_decision_case(db, current_user, case_id)
    except DecisionCaseError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"case_id": row.id, "events": decision_case_events(db, row.id, limit=limit)}


@router.post("/api/v1/decision-cases/{case_id}/shares", status_code=201, tags=["决策共享"])
def api_share_decision_case(
    case_id: str,
    body: DecisionShareBody,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    try:
        row = get_visible_decision_case(db, current_user, case_id)
        share = add_decision_share(
            db,
            row=row,
            actor=current_user,
            subject_type=body.subject_type,
            subject_id=body.subject_id,
            access=body.access,
        )
    except DecisionCaseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "id": share.id,
        "case_id": share.case_id,
        "subject_type": share.subject_type,
        "subject_id": share.subject_id,
        "access": share.access,
    }


@router.delete("/api/v1/decision-cases/{case_id}/shares/{share_id}", tags=["决策共享"])
def api_remove_decision_share(
    case_id: str,
    share_id: str,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    try:
        row = get_visible_decision_case(db, current_user, case_id)
        remove_decision_share(db, row=row, actor=current_user, share_id=share_id)
    except DecisionCaseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"deleted": share_id}


@router.post("/api/v1/decision-cases/{case_id}/preflight", tags=["业务执行"])
def api_preflight_decision_case(
    case_id: str,
    current_user: User = Depends(require_viewer),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    row = get_visible_decision_case(db, current_user, case_id)
    return preflight_decision_case(db, row=row)


@router.get("/api/v1/decision-cases/{case_id}/action-proposal", tags=["业务执行"])
def api_decision_action_proposal(
    case_id: str,
    current_user: User = Depends(require_viewer),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    row = get_visible_decision_case(db, current_user, case_id)
    return decision_action_proposal(db, row=row)


@router.post("/api/v1/decision-cases/{case_id}/execute", tags=["业务执行"])
def api_execute_decision_case(
    case_id: str,
    body: DecisionExecuteBody,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    try:
        row = get_visible_decision_case(db, current_user, case_id)
        if body.async_execute:
            task = enqueue_task(
                db,
                task_type="decision.execute",
                payload={
                    "case_id": row.id,
                    "actor_id": current_user.id,
                    "adapter": body.adapter,
                    "idempotency_key": body.idempotency_key,
                },
                dedupe_key=f"decision.execute:{row.id}:manual:{int(utcnow().timestamp())}",
                max_attempts=5,
            )
            return {"queued": True, "task_id": task.id, "case_id": row.id}
        row = execute_decision_case(
            db,
            row=row,
            actor_id=current_user.id,
            adapter_name=body.adapter,
            payload=body.payload,
            idempotency_key=body.idempotency_key,
        )
    except (DecisionCaseError, DecisionExecutionError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _audit(
        db,
        current_user,
        AuditAction.DECISION_CASE_OUTCOME,
        row.id,
        {"operation": "execute", "adapter": row.execution_adapter, "status": row.execution_status},
    )
    return decision_case_to_dict(row, db=db, include_events=True)


@router.post("/api/v1/decision-cases/{case_id}/compensate", tags=["业务执行"])
def api_compensate_decision_case(
    case_id: str,
    body: DecisionCompensateBody,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    try:
        row = get_visible_decision_case(db, current_user, case_id)
        if body.async_execute:
            task = enqueue_task(
                db,
                task_type="decision.compensate",
                payload={"case_id": row.id, "actor_id": current_user.id, "reason": body.reason},
                dedupe_key=f"decision.compensate:{row.id}:{int(utcnow().timestamp())}",
                max_attempts=5,
            )
            return {"queued": True, "task_id": task.id, "case_id": row.id}
        row = compensate_decision_case(
            db, row=row, actor_id=current_user.id, reason=body.reason
        )
    except (DecisionCaseError, DecisionExecutionError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return decision_case_to_dict(row, db=db, include_events=True)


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
            actor_id=current_user.id,
        )
        enqueue_task(
            db,
            task_type="decision.organization_memory",
            payload={"case_id": row.id},
            dedupe_key=f"decision.organization_memory:{row.id}",
            commit=False,
        )
        db.commit()
    except DecisionCaseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _audit(
        db,
        current_user,
        AuditAction.DECISION_CASE_OUTCOME,
        row.id,
        {"outcome_status": row.outcome_status, "metrics": body.metrics},
    )
    return decision_case_to_dict(row, db=db, include_events=True)


@router.post("/api/v1/decision-cases/sla/scan", tags=["决策 SLA"])
def api_scan_decision_sla(
    _: User = Depends(require_admin_user),
) -> Dict[str, Any]:
    from src.decision_sla import scan_decision_slas_once

    return scan_decision_slas_once()


@router.get("/api/v1/decision-cases/execution/adapters", tags=["业务执行"])
def api_execution_adapters(
    _: User = Depends(require_viewer),
) -> Dict[str, Any]:
    names = configured_adapter_names()
    return {"adapters": names, "total": len(names)}


@router.get("/api/v1/organization-learning", tags=["组织记忆"])
def api_organization_learning(
    kind: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=500),
    current_user: User = Depends(require_viewer),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    from src.db.models import OrganizationLearning
    from src.organization_memory import learning_to_dict

    query = db.query(OrganizationLearning)
    visible_ids = visible_decision_cases(db, current_user).with_entities(DecisionCase.id)
    query = query.filter(OrganizationLearning.case_id.in_(visible_ids))
    if kind:
        query = query.filter(OrganizationLearning.kind == kind.strip().lower())
    if status:
        query = query.filter(OrganizationLearning.status == status.strip().lower())
    rows = query.order_by(OrganizationLearning.created_at.desc()).limit(limit).all()
    return {"items": [learning_to_dict(row) for row in rows], "total": len(rows)}


@router.get("/api/v1/workflow/tasks", tags=["事件工作流"])
def api_workflow_tasks(
    status: Optional[str] = Query(None),
    task_type: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=500),
    _: User = Depends(require_admin_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    query = db.query(WorkflowTask)
    if status:
        query = query.filter(WorkflowTask.status == status.strip().lower())
    if task_type:
        query = query.filter(WorkflowTask.task_type == task_type.strip())
    rows = query.order_by(WorkflowTask.created_at.desc()).limit(limit).all()
    return {"items": [task_to_dict(row) for row in rows], "total": len(rows)}


@router.post("/api/v1/workflow/tasks/{task_id}/retry", tags=["事件工作流"])
def api_retry_workflow_task(
    task_id: str,
    _: User = Depends(require_admin_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    row = db.query(WorkflowTask).filter(WorkflowTask.id == task_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="工作流任务不存在")
    if row.status not in {"dead_letter", "failed", "retry"}:
        raise HTTPException(status_code=400, detail="当前任务状态不能重试")
    row.status = "retry"
    row.available_at = utcnow()
    row.last_error = None
    row.locked_by = None
    row.locked_at = None
    db.commit()
    db.refresh(row)
    return task_to_dict(row)


__all__ = [
    "DecisionCaseCreate",
    "DecisionCompensateBody",
    "DecisionEventIntake",
    "DecisionExecuteBody",
    "DecisionOutcomeBody",
    "DecisionResubmitBody",
    "DecisionReviewBody",
    "DecisionShareBody",
    "DecisionUpdateBody",
    "router",
]
