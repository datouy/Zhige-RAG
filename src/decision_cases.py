"""Decision-case lifecycle, approval governance and organizational event ledger."""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence

from sqlalchemy import and_, exists, func, or_
from sqlalchemy.orm import Session

from src.db.models import (
    DecisionApproval,
    DecisionCase,
    DecisionEvent,
    DecisionShare,
    KnowledgeBase,
    KnowledgeBaseMember,
    User,
)
from src.team_auth import ROLE_LEVEL, has_role, team_mode
from src.utils import utcnow


RISK_LEVELS = {"low", "medium", "high", "critical"}
ACTION_MODES = {"auto", "assisted", "manual", "blocked"}
VISIBILITY_SCOPES = {"private", "knowledge_base", "department", "organization"}
REVIEW_ACTIONS = {"approve", "reject", "request_changes"}
OUTCOME_STATUSES = {"succeeded", "failed", "reverted", "inconclusive"}
EDITABLE_STATUSES = {"pending_review", "changes_requested"}


class DecisionCaseError(ValueError):
    """Raised when a decision-case operation or transition is invalid."""


def _load_list(raw: Optional[str]) -> List[Any]:
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []


def _load_dict(raw: Optional[str]) -> Dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value else None


def _approval_to_dict(row: DecisionApproval) -> Dict[str, Any]:
    return {
        "id": row.id,
        "step_index": int(row.step_index or 0),
        "required_role": row.required_role,
        "assigned_to": row.assigned_to,
        "status": row.status,
        "reviewer_id": row.reviewer_id,
        "acting_for": row.acting_for,
        "note": row.note or "",
        "decided_at": _iso(row.decided_at),
        "created_at": _iso(row.created_at),
    }


def _event_to_dict(row: DecisionEvent) -> Dict[str, Any]:
    return {
        "id": row.id,
        "case_id": row.case_id,
        "sequence": row.sequence,
        "event_type": row.event_type,
        "actor_id": row.actor_id,
        "actor_type": row.actor_type,
        "summary": row.summary,
        "payload": _load_dict(row.payload_json),
        "created_at": _iso(row.created_at),
    }


def decision_case_to_dict(
    row: DecisionCase,
    *,
    now: Optional[datetime] = None,
    db: Optional[Session] = None,
    include_events: bool = False,
    events_limit: int = 100,
) -> Dict[str, Any]:
    """Serialize a case without trusting legacy JSON fragments."""
    now = now or utcnow()
    payload: Dict[str, Any] = {
        "id": row.id,
        "created_by": row.created_by,
        "assigned_to": row.assigned_to,
        "kb_id": row.kb_id,
        "agent_id": row.agent_id,
        "title": row.title,
        "decision_type": row.decision_type,
        "question": row.question,
        "event_summary": row.event_summary or "",
        "risk_level": row.risk_level,
        "action_mode": row.action_mode,
        "status": row.status,
        "impact": row.impact or "",
        "evidence": _load_list(row.evidence_json),
        "options": _load_list(row.options_json),
        "recommendation": row.recommendation or "",
        "decision_basis": row.decision_basis or "",
        "requires_approval": bool(row.requires_approval),
        "visibility": row.visibility or "private",
        "department": row.department,
        "amount": row.amount,
        "currency": row.currency or "CNY",
        "cost_budget_amount": row.cost_budget_amount,
        "cost_amount": float(row.cost_amount or 0.0),
        "token_usage": _load_dict(row.token_usage_json),
        "source_event_id": row.source_event_id,
        "source_channel": row.source_channel or "manual",
        "auto_generated": bool(row.auto_generated),
        "approval_chain": _load_list(row.approval_chain_json),
        "approval_snapshot": _load_dict(row.approval_snapshot_json),
        "sla_snapshot": _load_dict(row.sla_snapshot_json),
        "escalation_chain": _load_list(row.escalation_snapshot_json),
        "current_approval_step": int(row.current_approval_step or 0),
        "sla_due_at": _iso(row.sla_due_at),
        "sla_overdue": bool(
            row.sla_due_at
            and row.status in {"pending_review", "changes_requested", "approved", "executing"}
            and row.sla_due_at <= now
        ),
        "sla_escalation_level": int(row.sla_escalation_level or 0),
        "sla_last_notified_at": _iso(row.sla_last_notified_at),
        "reviewed_by": row.reviewed_by,
        "reviewed_at": _iso(row.reviewed_at),
        "review_note": row.review_note or "",
        "execution_adapter": row.execution_adapter,
        "execution_payload": _load_dict(row.execution_payload_json),
        "execution_idempotency_key": row.execution_idempotency_key,
        "execution_status": row.execution_status,
        "execution_attempts": int(row.execution_attempts or 0),
        "execution_receipt": _load_dict(row.execution_receipt_json),
        "execution_last_error": row.execution_last_error,
        "execution_next_retry_at": _iso(row.execution_next_retry_at),
        "compensation_receipt": _load_dict(row.compensation_receipt_json),
        "compensated_at": _iso(row.compensated_at),
        "executed_at": _iso(row.executed_at),
        "outcome_status": row.outcome_status,
        "outcome_summary": row.outcome_summary or "",
        "outcome_metrics": _load_dict(row.outcome_metrics_json),
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
        "version": int(row.version or 1),
    }
    if db is not None:
        approvals = (
            db.query(DecisionApproval)
            .filter(DecisionApproval.case_id == row.id)
            .order_by(DecisionApproval.step_index.asc())
            .all()
        )
        payload["approvals"] = [_approval_to_dict(item) for item in approvals]
        if include_events:
            events = (
                db.query(DecisionEvent)
                .filter(DecisionEvent.case_id == row.id)
                .order_by(DecisionEvent.sequence.desc())
                .limit(max(1, min(events_limit, 500)))
                .all()
            )
            payload["events"] = [_event_to_dict(item) for item in reversed(events)]
    return payload


def record_decision_event(
    db: Session,
    *,
    case_id: str,
    event_type: str,
    actor_id: Optional[str],
    summary: str,
    payload: Optional[Dict[str, Any]] = None,
    actor_type: str = "user",
) -> DecisionEvent:
    """Append an immutable event. The caller owns the transaction."""
    current = (
        db.query(func.max(DecisionEvent.sequence))
        .filter(DecisionEvent.case_id == case_id)
        .scalar()
        or 0
    )
    event = DecisionEvent(
        id=str(uuid.uuid4()),
        case_id=case_id,
        sequence=int(current) + 1,
        event_type=event_type.strip()[:80],
        actor_id=actor_id,
        actor_type=actor_type,
        summary=(summary or event_type).strip()[:500],
        payload_json=_json(payload or {}),
    )
    db.add(event)
    return event


def decision_case_events(
    db: Session, case_id: str, *, limit: int = 200
) -> List[Dict[str, Any]]:
    rows = (
        db.query(DecisionEvent)
        .filter(DecisionEvent.case_id == case_id)
        .order_by(DecisionEvent.sequence.asc())
        .limit(max(1, min(limit, 1000)))
        .all()
    )
    return [_event_to_dict(row) for row in rows]


def visible_decision_cases(db: Session, user: User):
    """Return cases visible through ownership, team scope or explicit sharing."""
    query = db.query(DecisionCase)
    if has_role(user, "admin"):
        return query

    member_kbs = db.query(KnowledgeBaseMember.kb_id).filter(
        KnowledgeBaseMember.user_id == user.id
    )
    owned_kbs = db.query(KnowledgeBase.id).filter(KnowledgeBase.user_id == user.id)
    shared = exists().where(
        and_(
            DecisionShare.case_id == DecisionCase.id,
            or_(
                and_(
                    DecisionShare.subject_type == "user",
                    DecisionShare.subject_id == user.id,
                ),
                and_(
                    DecisionShare.subject_type == "department",
                    DecisionShare.subject_id == (user.department or ""),
                ),
            ),
        )
    )
    kb_visible = and_(
        DecisionCase.visibility == "knowledge_base",
        or_(
            DecisionCase.kb_id.in_(member_kbs),
            DecisionCase.kb_id.in_(owned_kbs),
        ),
    )
    department_visible = and_(
        DecisionCase.visibility == "department",
        DecisionCase.department == (user.department or ""),
    )
    return query.filter(
        or_(
            DecisionCase.created_by == user.id,
            DecisionCase.assigned_to == user.id,
            DecisionCase.visibility == "organization",
            kb_visible,
            department_visible,
            shared,
        )
    )


def get_visible_decision_case(db: Session, user: User, case_id: str) -> DecisionCase:
    row = visible_decision_cases(db, user).filter(DecisionCase.id == case_id).first()
    if row is None:
        raise DecisionCaseError("决策案例不存在或无权访问")
    return row


def decision_case_access(db: Session, user: User, row: DecisionCase) -> str:
    """Return viewer/editor/admin access for one case."""
    if has_role(user, "admin"):
        return "admin"
    if row.created_by == user.id or row.assigned_to == user.id:
        return "editor"
    share = (
        db.query(DecisionShare)
        .filter(
            DecisionShare.case_id == row.id,
            or_(
                and_(
                    DecisionShare.subject_type == "user",
                    DecisionShare.subject_id == user.id,
                ),
                and_(
                    DecisionShare.subject_type == "department",
                    DecisionShare.subject_id == (user.department or ""),
                ),
            ),
        )
        .order_by(DecisionShare.access.desc())
        .first()
    )
    if share is not None:
        return share.access
    if row.kb_id and team_mode():
        kb = db.query(KnowledgeBase).filter(KnowledgeBase.id == row.kb_id).first()
        if kb is not None and kb.user_id == user.id:
            return "editor"
        member = (
            db.query(KnowledgeBaseMember)
            .filter(
                KnowledgeBaseMember.kb_id == row.kb_id,
                KnowledgeBaseMember.user_id == user.id,
            )
            .first()
        )
        return member.role if member is not None else "viewer"
    return "viewer"


def _threshold(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def default_approval_chain(
    *,
    risk_level: str,
    amount: Optional[float],
    has_knowledge_base: bool,
) -> List[Dict[str, Any]]:
    """Build a deterministic approval chain from risk and amount thresholds."""
    dual_limit = _threshold("ZHIGE_DECISION_DUAL_APPROVAL_AMOUNT", 100000.0)
    admin_limit = _threshold("ZHIGE_DECISION_ADMIN_APPROVAL_AMOUNT", 500000.0)
    if risk_level == "critical":
        return [
            {
                "step": 0,
                "required_role": "admin",
                "label": "关键风险管理员终审",
                "requires_knowledge_access": has_knowledge_base,
            }
        ]
    chain: List[Dict[str, Any]] = [
        {"step": 0, "required_role": "editor", "label": "业务负责人复核"}
    ]
    if risk_level == "high" or (amount is not None and amount >= dual_limit):
        chain.append({"step": 1, "required_role": "editor", "label": "风险或金额复核"})
    if risk_level == "critical" or (amount is not None and amount >= admin_limit):
        chain.append({"step": len(chain), "required_role": "admin", "label": "管理员终审"})
    if has_knowledge_base:
        chain[0]["requires_knowledge_access"] = True
    return chain


def _normalize_approval_chain(
    supplied: Optional[Sequence[Dict[str, Any]]],
    *,
    risk_level: str,
    amount: Optional[float],
    has_knowledge_base: bool,
) -> List[Dict[str, Any]]:
    if not supplied:
        return default_approval_chain(
            risk_level=risk_level,
            amount=amount,
            has_knowledge_base=has_knowledge_base,
        )
    normalized: List[Dict[str, Any]] = []
    for index, raw in enumerate(supplied[:10]):
        if not isinstance(raw, dict):
            raise DecisionCaseError(f"审批链第 {index + 1} 步格式无效")
        role = str(raw.get("required_role") or raw.get("role") or "editor").lower()
        if role not in ROLE_LEVEL:
            raise DecisionCaseError(f"审批链第 {index + 1} 步角色无效: {role}")
        normalized.append(
            {
                "step": index,
                "required_role": role,
                "label": str(raw.get("label") or f"第 {index + 1} 级审批")[:100],
                "assigned_to": str(raw.get("assigned_to") or "").strip() or None,
            }
        )
    if risk_level == "critical" and not any(
        step["required_role"] == "admin" for step in normalized
    ):
        raise DecisionCaseError("关键风险案例的审批链必须包含管理员终审")
    return normalized


def _normalize_escalation_chain(
    supplied: Optional[Sequence[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    """Freeze the employee escalation route at case intake time."""
    normalized: List[Dict[str, Any]] = []
    for index, raw in enumerate(supplied or []):
        if not isinstance(raw, dict):
            continue
        try:
            level = int(raw.get("level") or index + 1)
        except (TypeError, ValueError):
            level = index + 1
        assigned_to = str(raw.get("assigned_to") or raw.get("user_id") or "").strip()
        department = str(raw.get("department") or "").strip()
        if not assigned_to and not department:
            continue
        role = str(raw.get("required_role") or "editor").strip().lower()
        if role not in ROLE_LEVEL:
            role = "editor"
        normalized.append(
            {
                "level": max(1, level),
                "assigned_to": assigned_to or None,
                "department": department or None,
                "required_role": role,
                "label": str(raw.get("label") or f"第 {max(1, level)} 级升级")[:100],
            }
        )
        if len(normalized) >= 20:
            break
    normalized.sort(key=lambda item: (int(item["level"]), str(item.get("department") or "")))
    return normalized


def create_decision_case(
    db: Session,
    *,
    created_by: str,
    title: str,
    decision_type: str,
    question: str,
    risk_level: str = "medium",
    action_mode: str = "assisted",
    event_summary: str = "",
    impact: Optional[str] = None,
    kb_id: Optional[str] = None,
    agent_id: Optional[str] = None,
    assigned_to: Optional[str] = None,
    evidence: Optional[List[Dict[str, Any]]] = None,
    options: Optional[List[Dict[str, Any]]] = None,
    recommendation: Optional[str] = None,
    decision_basis: Optional[str] = None,
    requires_approval: bool = True,
    sla_due_at: Optional[datetime] = None,
    visibility: str = "private",
    department: Optional[str] = None,
    amount: Optional[float] = None,
    currency: str = "CNY",
    cost_budget_amount: Optional[float] = None,
    cost_amount: float = 0.0,
    token_usage: Optional[Dict[str, Any]] = None,
    approval_chain: Optional[Sequence[Dict[str, Any]]] = None,
    sla_snapshot: Optional[Dict[str, Any]] = None,
    escalation_chain: Optional[Sequence[Dict[str, Any]]] = None,
    source_event_id: Optional[str] = None,
    source_channel: str = "manual",
    auto_generated: bool = False,
    execution_adapter: Optional[str] = None,
    execution_payload: Optional[Dict[str, Any]] = None,
    execution_idempotency_key: Optional[str] = None,
) -> DecisionCase:
    title = (title or "").strip()[:200]
    decision_type = (decision_type or "").strip()[:80]
    question = (question or "").strip()
    risk_level = (risk_level or "medium").strip().lower()
    action_mode = (action_mode or "assisted").strip().lower()
    visibility = (visibility or "private").strip().lower()
    currency = (currency or "CNY").strip().upper()[:8]
    if not title or not decision_type or not question:
        raise DecisionCaseError("标题、决策类型和决策问题不能为空")
    if risk_level not in RISK_LEVELS:
        raise DecisionCaseError(f"无效风险等级: {risk_level}")
    if action_mode not in ACTION_MODES:
        raise DecisionCaseError(f"无效执行方式: {action_mode}")
    if visibility not in VISIBILITY_SCOPES:
        raise DecisionCaseError(f"无效可见范围: {visibility}")
    if visibility == "knowledge_base" and not kb_id:
        raise DecisionCaseError("按知识库共享时必须指定 kb_id")
    if visibility == "department" and not (department or "").strip():
        raise DecisionCaseError("按部门共享时必须指定部门")
    if amount is not None and amount < 0:
        raise DecisionCaseError("决策金额不能为负数")
    if cost_budget_amount is not None and cost_budget_amount < 0:
        raise DecisionCaseError("执行成本预算不能为负数")
    if source_event_id:
        existing = (
            db.query(DecisionCase)
            .filter(DecisionCase.source_event_id == source_event_id)
            .first()
        )
        if existing is not None:
            if existing.created_by != created_by:
                raise DecisionCaseError("该业务事件已被处理")
            return existing

    if risk_level in {"high", "critical"}:
        requires_approval = True
    chain = (
        _normalize_approval_chain(
            approval_chain,
            risk_level=risk_level,
            amount=amount,
            has_knowledge_base=bool(kb_id),
        )
        if requires_approval
        else []
    )
    escalation_snapshot = _normalize_escalation_chain(escalation_chain)
    status = "pending_review" if requires_approval else "approved"
    row = DecisionCase(
        created_by=created_by,
        assigned_to=assigned_to,
        kb_id=kb_id,
        agent_id=agent_id,
        title=title,
        decision_type=decision_type,
        question=question,
        event_summary=(event_summary or "").strip(),
        risk_level=risk_level,
        action_mode=action_mode,
        status=status,
        impact=(impact or "").strip() or None,
        evidence_json=_json(evidence or []),
        options_json=_json(options or []),
        recommendation=(recommendation or "").strip() or None,
        decision_basis=(decision_basis or "").strip() or None,
        requires_approval=requires_approval,
        sla_due_at=sla_due_at,
        visibility=visibility,
        department=(department or "").strip()[:100] or None,
        amount=amount,
        currency=currency,
        cost_budget_amount=cost_budget_amount,
        cost_amount=max(0.0, float(cost_amount or 0.0)),
        token_usage_json=_json(token_usage or {}),
        source_event_id=(source_event_id or "").strip()[:128] or None,
        source_channel=(source_channel or "manual").strip()[:40],
        auto_generated=auto_generated,
        approval_chain_json=_json(chain),
        approval_snapshot_json=_json(
            {
                "captured_at": utcnow().isoformat(),
                "risk_level": risk_level,
                "amount": amount,
                "currency": currency,
                "steps": chain,
            }
        ),
        sla_snapshot_json=_json(sla_snapshot or {}),
        escalation_snapshot_json=_json(escalation_snapshot),
        current_approval_step=0,
        execution_adapter=(execution_adapter or "").strip()[:80] or None,
        execution_payload_json=_json(execution_payload or {}),
        execution_idempotency_key=(
            (execution_idempotency_key or "").strip()[:128] or None
        ),
        execution_status="pending" if action_mode == "auto" else None,
    )
    db.add(row)
    db.flush()
    for step in chain:
        db.add(
            DecisionApproval(
                case_id=row.id,
                step_index=int(step["step"]),
                required_role=step["required_role"],
                assigned_to=step.get("assigned_to"),
                status="pending" if int(step["step"]) == 0 else "waiting",
            )
        )
    record_decision_event(
        db,
        case_id=row.id,
        event_type="case.created",
        actor_id=created_by,
        summary="创建决策案例",
        payload={
            "status": row.status,
            "risk_level": risk_level,
            "action_mode": action_mode,
            "visibility": visibility,
            "approval_chain": chain,
            "sla_snapshot": sla_snapshot or {},
            "escalation_chain": escalation_snapshot,
            "source_channel": row.source_channel,
            "auto_generated": auto_generated,
        },
    )
    db.commit()
    db.refresh(row)
    return row


def update_decision_case(
    db: Session,
    *,
    row: DecisionCase,
    actor: User,
    changes: Dict[str, Any],
    note: str = "",
) -> DecisionCase:
    if row.status not in EDITABLE_STATUSES:
        raise DecisionCaseError("只有待复核或待补充案例可以修改")
    if row.created_by != actor.id and not has_role(actor, "admin"):
        raise DecisionCaseError("只有创建者或管理员可以修改案例")

    allowed = {
        "title", "question", "event_summary", "impact", "risk_level",
        "action_mode", "evidence", "options", "recommendation", "decision_basis",
        "sla_due_at", "amount", "currency", "cost_budget_amount", "execution_adapter", "execution_payload",
    }
    diff: Dict[str, Any] = {}
    for key, value in changes.items():
        if key not in allowed or value is None:
            continue
        if key == "risk_level":
            normalized = str(value).strip().lower()
            if normalized not in RISK_LEVELS:
                raise DecisionCaseError(f"无效风险等级: {normalized}")
            if normalized in {"high", "critical"}:
                row.requires_approval = True
            value = normalized
        elif key == "action_mode":
            normalized = str(value).strip().lower()
            if normalized not in ACTION_MODES:
                raise DecisionCaseError(f"无效执行方式: {normalized}")
            value = normalized
        elif key in {"evidence", "options"}:
            if not isinstance(value, list):
                raise DecisionCaseError(f"{key} 必须是数组")
            attr = f"{key}_json"
            old = _load_list(getattr(row, attr))
            diff[key] = {"before": old, "after": value}
            setattr(row, attr, _json(value))
            continue
        elif key == "execution_payload":
            if not isinstance(value, dict):
                raise DecisionCaseError("execution_payload 必须是对象")
            attr = "execution_payload_json"
            old = _load_dict(getattr(row, attr))
            diff[key] = {"before": old, "after": value}
            setattr(row, attr, _json(value))
            continue
        elif key == "amount":
            value = float(value)
            if value < 0:
                raise DecisionCaseError("决策金额不能为负数")
        old = getattr(row, key)
        diff[key] = {"before": _iso(old) if isinstance(old, datetime) else old, "after": value}
        setattr(row, key, value)

    if not diff:
        raise DecisionCaseError("没有可修改的字段")
    row.version = int(row.version or 1) + 1
    record_decision_event(
        db,
        case_id=row.id,
        event_type="case.updated",
        actor_id=actor.id,
        summary=(note or "更新决策案例内容").strip()[:500],
        payload={"changes": diff, "version": row.version},
    )
    db.commit()
    db.refresh(row)
    return row


def review_decision_case(
    db: Session,
    *,
    row: DecisionCase,
    reviewer: User,
    action: str,
    note: Optional[str] = None,
    acting_for: Optional[str] = None,
) -> DecisionCase:
    action = (action or "").strip().lower()
    if action not in REVIEW_ACTIONS:
        raise DecisionCaseError(f"无效复核动作: {action}")
    if row.status not in {"pending_review", "changes_requested"}:
        raise DecisionCaseError("只有待复核或待补充案例可以审批")
    if row.risk_level == "critical" and not has_role(reviewer, "admin"):
        raise DecisionCaseError("关键风险案例需要管理员复核")
    if row.created_by == reviewer.id and not has_role(reviewer, "admin"):
        raise DecisionCaseError("职责分离要求：创建人不能审批自己创建的案例")

    step = (
        db.query(DecisionApproval)
        .filter(
            DecisionApproval.case_id == row.id,
            DecisionApproval.step_index == int(row.current_approval_step or 0),
        )
        .first()
    )
    if step is None:
        step = DecisionApproval(
            case_id=row.id,
            step_index=int(row.current_approval_step or 0),
            required_role="editor",
            status="pending",
        )
        db.add(step)
        db.flush()
    if step.status not in {"pending", "changes_requested"}:
        raise DecisionCaseError("当前审批步骤尚未轮到或已经处理")
    if not has_role(reviewer, step.required_role):
        raise DecisionCaseError(f"当前步骤需要 {step.required_role} 权限")
    if step.assigned_to and reviewer.id != step.assigned_to:
        if not (acting_for and acting_for == step.assigned_to and has_role(reviewer, "admin")):
            raise DecisionCaseError("当前步骤指定了其他审批人")
    if acting_for and acting_for != step.assigned_to:
        raise DecisionCaseError("代理审批对象与当前步骤审批人不一致")

    note = (note or "").strip()[:4000] or None
    step.reviewer_id = reviewer.id
    step.acting_for = acting_for
    step.note = note
    step.decided_at = utcnow()
    row.reviewed_by = reviewer.id
    row.reviewed_at = step.decided_at
    row.review_note = note

    if action == "request_changes":
        step.status = "changes_requested"
        row.status = "changes_requested"
        summary = "审批人要求补充材料"
    elif action == "reject":
        step.status = "rejected"
        row.status = "rejected"
        summary = "审批人拒绝决策建议"
        (
            db.query(DecisionApproval)
            .filter(
                DecisionApproval.case_id == row.id,
                DecisionApproval.step_index > step.step_index,
            )
            .update({DecisionApproval.status: "skipped"}, synchronize_session=False)
        )
    else:
        step.status = "approved"
        next_step = (
            db.query(DecisionApproval)
            .filter(
                DecisionApproval.case_id == row.id,
                DecisionApproval.step_index > step.step_index,
            )
            .order_by(DecisionApproval.step_index.asc())
            .first()
        )
        if next_step is None:
            row.status = "approved"
            summary = "全部审批通过"
        else:
            row.current_approval_step = int(next_step.step_index)
            next_step.status = "pending"
            row.status = "pending_review"
            summary = f"第 {step.step_index + 1} 级审批通过，进入下一级"

    row.version = int(row.version or 1) + 1
    record_decision_event(
        db,
        case_id=row.id,
        event_type=f"approval.{action}",
        actor_id=reviewer.id,
        summary=summary,
        payload={
            "step_index": step.step_index,
            "required_role": step.required_role,
            "note": note,
            "acting_for": acting_for,
            "new_status": row.status,
            "version": row.version,
        },
    )
    db.commit()
    db.refresh(row)
    return row


def resubmit_decision_case(
    db: Session, *, row: DecisionCase, actor: User, note: str = ""
) -> DecisionCase:
    if row.status != "changes_requested":
        raise DecisionCaseError("只有待补充案例可以重新提交")
    if row.created_by != actor.id and not has_role(actor, "admin"):
        raise DecisionCaseError("只有创建者或管理员可以重新提交")
    step = (
        db.query(DecisionApproval)
        .filter(
            DecisionApproval.case_id == row.id,
            DecisionApproval.step_index == int(row.current_approval_step or 0),
        )
        .first()
    )
    if step is not None:
        step.status = "pending"
        step.reviewer_id = None
        step.acting_for = None
        step.note = None
        step.decided_at = None
    row.status = "pending_review"
    row.version = int(row.version or 1) + 1
    record_decision_event(
        db,
        case_id=row.id,
        event_type="case.resubmitted",
        actor_id=actor.id,
        summary=(note or "补充材料后重新提交").strip()[:500],
        payload={"current_approval_step": row.current_approval_step},
    )
    db.commit()
    db.refresh(row)
    return row


def record_decision_outcome(
    db: Session,
    *,
    row: DecisionCase,
    outcome_status: str,
    summary: str,
    metrics: Optional[Dict[str, Any]] = None,
    actor_id: Optional[str] = None,
) -> DecisionCase:
    outcome_status = (outcome_status or "").strip().lower()
    if outcome_status not in OUTCOME_STATUSES:
        raise DecisionCaseError(f"无效执行结果: {outcome_status}")
    if row.status not in {"approved", "executing", "failed"}:
        raise DecisionCaseError("只有已批准或执行中的案例可以记录执行结果")
    summary = (summary or "").strip()
    if not summary:
        raise DecisionCaseError("执行结果说明不能为空")
    row.outcome_status = outcome_status
    row.outcome_summary = summary[:8000]
    row.outcome_metrics_json = _json(metrics or {})
    row.executed_at = utcnow()
    row.status = {
        "succeeded": "completed",
        "failed": "failed",
        "reverted": "failed",
        "inconclusive": "inconclusive",
    }[outcome_status]
    row.version = int(row.version or 1) + 1
    record_decision_event(
        db,
        case_id=row.id,
        event_type="outcome.recorded",
        actor_id=actor_id or row.created_by,
        summary=f"记录执行结果：{outcome_status}",
        payload={"summary": summary[:8000], "metrics": metrics or {}},
    )
    db.commit()
    db.refresh(row)
    return row


def add_decision_share(
    db: Session,
    *,
    row: DecisionCase,
    actor: User,
    subject_type: str,
    subject_id: str,
    access: str = "viewer",
) -> DecisionShare:
    subject_type = (subject_type or "").strip().lower()
    access = (access or "viewer").strip().lower()
    if subject_type not in {"user", "department"}:
        raise DecisionCaseError("共享对象类型必须是 user 或 department")
    if access not in {"viewer", "editor"}:
        raise DecisionCaseError("共享权限必须是 viewer 或 editor")
    if row.created_by != actor.id and not has_role(actor, "admin"):
        raise DecisionCaseError("只有创建者或管理员可以共享案例")
    subject_id = (subject_id or "").strip()
    if not subject_id:
        raise DecisionCaseError("共享对象不能为空")
    if subject_type == "user":
        user = db.query(User).filter(User.id == subject_id, User.is_active.is_(True)).first()
        if user is None:
            raise DecisionCaseError("共享用户不存在或已停用")
    existing = (
        db.query(DecisionShare)
        .filter(
            DecisionShare.case_id == row.id,
            DecisionShare.subject_type == subject_type,
            DecisionShare.subject_id == subject_id,
            DecisionShare.access == access,
        )
        .first()
    )
    if existing is not None:
        return existing
    share = DecisionShare(
        case_id=row.id,
        subject_type=subject_type,
        subject_id=subject_id,
        access=access,
        created_by=actor.id,
    )
    db.add(share)
    row.version = int(row.version or 1) + 1
    record_decision_event(
        db,
        case_id=row.id,
        event_type="share.created",
        actor_id=actor.id,
        summary=f"共享给{subject_type}:{subject_id}",
        payload={"access": access},
    )
    db.commit()
    db.refresh(share)
    return share


def remove_decision_share(
    db: Session, *, row: DecisionCase, actor: User, share_id: str
) -> None:
    if row.created_by != actor.id and not has_role(actor, "admin"):
        raise DecisionCaseError("只有创建者或管理员可以取消共享")
    share = (
        db.query(DecisionShare)
        .filter(DecisionShare.id == share_id, DecisionShare.case_id == row.id)
        .first()
    )
    if share is None:
        raise DecisionCaseError("共享授权不存在")
    db.delete(share)
    row.version = int(row.version or 1) + 1
    record_decision_event(
        db,
        case_id=row.id,
        event_type="share.removed",
        actor_id=actor.id,
        summary="取消案例共享",
        payload={"share_id": share_id},
    )
    db.commit()


def decision_case_summary(
    rows: Iterable[DecisionCase], *, now: Optional[datetime] = None
) -> Dict[str, Any]:
    now = now or utcnow()
    items = list(rows)
    terminal = [row for row in items if row.outcome_status]
    succeeded = sum(1 for row in terminal if row.outcome_status == "succeeded")
    return {
        "total": len(items),
        "pending_review": sum(1 for row in items if row.status == "pending_review"),
        "changes_requested": sum(1 for row in items if row.status == "changes_requested"),
        "approved": sum(1 for row in items if row.status == "approved"),
        "executing": sum(1 for row in items if row.status == "executing"),
        "rejected": sum(1 for row in items if row.status == "rejected"),
        "completed": sum(1 for row in items if row.status == "completed"),
        "failed": sum(1 for row in items if row.status == "failed"),
        "inconclusive": sum(1 for row in items if row.status == "inconclusive"),
        "overdue": sum(
            1
            for row in items
            if row.sla_due_at
            and row.status in {"pending_review", "changes_requested", "approved", "executing"}
            and row.sla_due_at <= now
        ),
        "escalated": sum(1 for row in items if int(row.sla_escalation_level or 0) > 0),
        "by_risk": {
            level: sum(1 for row in items if row.risk_level == level)
            for level in sorted(RISK_LEVELS)
        },
        "by_action_mode": {
            mode: sum(1 for row in items if row.action_mode == mode)
            for mode in sorted(ACTION_MODES)
        },
        "outcome_recorded": len(terminal),
        "outcome_success_rate": round(succeeded / len(terminal), 4) if terminal else None,
    }


def decision_quality_metrics(
    rows: Iterable[DecisionCase], *, now: Optional[datetime] = None
) -> Dict[str, Any]:
    """Business decision metrics used by the intelligent-organization dashboard."""
    now = now or utcnow()
    items = list(rows)
    reviewed = [row for row in items if row.reviewed_at is not None]
    completed = [row for row in items if row.outcome_status]
    edited = [
        row for row in items
        if int(row.version or 1) > 1 and row.status not in {"pending_review"}
    ]
    latencies = [
        max(0.0, (row.reviewed_at - row.created_at).total_seconds() / 60.0)
        for row in reviewed
        if row.created_at is not None and row.reviewed_at is not None
    ]
    execution_latencies = [
        max(0.0, (row.executed_at - row.reviewed_at).total_seconds() / 60.0)
        for row in completed
        if row.reviewed_at is not None and row.executed_at is not None
    ]
    failed = [row for row in completed if row.outcome_status != "succeeded"]
    adopted = [
        row for row in reviewed
        if row.status in {"approved", "executing", "completed", "failed", "inconclusive"}
    ]
    rework_values = []
    for row in completed:
        metrics = _load_dict(row.outcome_metrics_json)
        if "rework_count" in metrics:
            try:
                rework_values.append(float(metrics["rework_count"]))
            except (TypeError, ValueError):
                pass
    return {
        "generated_at": now.isoformat(),
        "recommendation_adoption_rate": round(len(adopted) / len(reviewed), 4) if reviewed else None,
        "human_rewrite_rate": round(len(edited) / len(items), 4) if items else None,
        "misapproval_rate": round(
            sum(1 for row in failed if row.reviewed_at is not None) / len(adopted), 4
        ) if adopted else None,
        "approval_rejection_rate": round(
            sum(1 for row in items if row.status == "rejected") / len(reviewed), 4
        ) if reviewed else None,
        "outcome_failure_rate": round(len(failed) / len(completed), 4) if completed else None,
        "rework_rate": round(
            sum(1 for value in rework_values if value > 0) / len(rework_values), 4
        ) if rework_values else None,
        "median_decision_latency_minutes": _median(latencies),
        "median_execution_latency_minutes": _median(execution_latencies),
        "decision_volume": len(items),
        "outcome_success_rate": (
            round(sum(1 for row in completed if row.outcome_status == "succeeded") / len(completed), 4)
            if completed else None
        ),
    }


def _median(values: List[float]) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return round(ordered[middle], 2)
    return round((ordered[middle - 1] + ordered[middle]) / 2.0, 2)


__all__ = [
    "ACTION_MODES",
    "DecisionCaseError",
    "EDITABLE_STATUSES",
    "OUTCOME_STATUSES",
    "REVIEW_ACTIONS",
    "RISK_LEVELS",
    "VISIBILITY_SCOPES",
    "add_decision_share",
    "create_decision_case",
    "decision_case_access",
    "decision_case_events",
    "decision_case_summary",
    "decision_case_to_dict",
    "decision_quality_metrics",
    "get_visible_decision_case",
    "record_decision_event",
    "record_decision_outcome",
    "remove_decision_share",
    "resubmit_decision_case",
    "review_decision_case",
    "update_decision_case",
    "visible_decision_cases",
]
