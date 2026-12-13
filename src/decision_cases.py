"""Decision-case lifecycle for knowledge-driven organizational decisions."""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import or_
from sqlalchemy.orm import Session

from src.db.models import DecisionCase, User
from src.team_auth import has_role


RISK_LEVELS = {"low", "medium", "high", "critical"}
ACTION_MODES = {"auto", "assisted", "manual", "blocked"}
REVIEW_ACTIONS = {"approve", "reject"}
OUTCOME_STATUSES = {"succeeded", "failed", "reverted", "inconclusive"}


class DecisionCaseError(ValueError):
    """Raised when a decision-case transition is invalid."""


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


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value else None


def decision_case_to_dict(row: DecisionCase, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Serialize a case without trusting legacy JSON fragments."""
    now = now or datetime.utcnow()
    return {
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
        "sla_due_at": _iso(row.sla_due_at),
        "sla_overdue": bool(
            row.sla_due_at
            and row.status in {"pending_review", "approved"}
            and row.sla_due_at <= now
        ),
        "reviewed_by": row.reviewed_by,
        "reviewed_at": _iso(row.reviewed_at),
        "review_note": row.review_note or "",
        "executed_at": _iso(row.executed_at),
        "outcome_status": row.outcome_status,
        "outcome_summary": row.outcome_summary or "",
        "outcome_metrics": _load_dict(row.outcome_metrics_json),
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def visible_decision_cases(db: Session, user: User):
    """Admins see all cases; other users see cases they own or are assigned."""
    query = db.query(DecisionCase)
    if not has_role(user, "admin"):
        query = query.filter(
            or_(
                DecisionCase.created_by == user.id,
                DecisionCase.assigned_to == user.id,
            )
        )
    return query


def get_visible_decision_case(db: Session, user: User, case_id: str) -> DecisionCase:
    row = visible_decision_cases(db, user).filter(DecisionCase.id == case_id).first()
    if row is None:
        raise DecisionCaseError("决策案例不存在或无权访问")
    return row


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
) -> DecisionCase:
    title = (title or "").strip()[:200]
    decision_type = (decision_type or "").strip()[:80]
    question = (question or "").strip()
    risk_level = (risk_level or "medium").strip().lower()
    action_mode = (action_mode or "assisted").strip().lower()
    if not title or not decision_type or not question:
        raise DecisionCaseError("标题、决策类型和决策问题不能为空")
    if risk_level not in RISK_LEVELS:
        raise DecisionCaseError(f"无效风险等级: {risk_level}")
    if action_mode not in ACTION_MODES:
        raise DecisionCaseError(f"无效执行方式: {action_mode}")

    # High-risk decisions always retain human review, even if the caller omits it.
    if risk_level in {"high", "critical"}:
        requires_approval = True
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
        evidence_json=json.dumps(evidence or [], ensure_ascii=False),
        options_json=json.dumps(options or [], ensure_ascii=False),
        recommendation=(recommendation or "").strip() or None,
        decision_basis=(decision_basis or "").strip() or None,
        requires_approval=requires_approval,
        sla_due_at=sla_due_at,
    )
    db.add(row)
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
) -> DecisionCase:
    action = (action or "").strip().lower()
    if action not in REVIEW_ACTIONS:
        raise DecisionCaseError(f"无效复核动作: {action}")
    if row.status != "pending_review":
        raise DecisionCaseError("只有待复核案例可以批准或拒绝")
    if row.risk_level == "critical" and not has_role(reviewer, "admin"):
        raise DecisionCaseError("关键风险案例需要管理员复核")
    row.status = "approved" if action == "approve" else "rejected"
    row.reviewed_by = reviewer.id
    row.reviewed_at = datetime.utcnow()
    row.review_note = (note or "").strip()[:4000] or None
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
) -> DecisionCase:
    outcome_status = (outcome_status or "").strip().lower()
    if outcome_status not in OUTCOME_STATUSES:
        raise DecisionCaseError(f"无效执行结果: {outcome_status}")
    if row.status != "approved":
        raise DecisionCaseError("只有已批准案例可以记录执行结果")
    summary = (summary or "").strip()
    if not summary:
        raise DecisionCaseError("执行结果说明不能为空")
    row.outcome_status = outcome_status
    row.outcome_summary = summary[:8000]
    row.outcome_metrics_json = json.dumps(metrics or {}, ensure_ascii=False)
    row.executed_at = datetime.utcnow()
    row.status = {
        "succeeded": "completed",
        "failed": "failed",
        "reverted": "failed",
        "inconclusive": "inconclusive",
    }[outcome_status]
    db.commit()
    db.refresh(row)
    return row


def decision_case_summary(rows: Iterable[DecisionCase], *, now: Optional[datetime] = None) -> Dict[str, Any]:
    now = now or datetime.utcnow()
    items = list(rows)
    terminal = [row for row in items if row.outcome_status]
    succeeded = sum(1 for row in terminal if row.outcome_status == "succeeded")
    return {
        "total": len(items),
        "pending_review": sum(1 for row in items if row.status == "pending_review"),
        "approved": sum(1 for row in items if row.status == "approved"),
        "rejected": sum(1 for row in items if row.status == "rejected"),
        "completed": sum(1 for row in items if row.status == "completed"),
        "failed": sum(1 for row in items if row.status == "failed"),
        "inconclusive": sum(1 for row in items if row.status == "inconclusive"),
        "overdue": sum(
            1
            for row in items
            if row.sla_due_at
            and row.status in {"pending_review", "approved"}
            and row.sla_due_at <= now
        ),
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


__all__ = [
    "ACTION_MODES",
    "DecisionCaseError",
    "OUTCOME_STATUSES",
    "RISK_LEVELS",
    "create_decision_case",
    "decision_case_summary",
    "decision_case_to_dict",
    "get_visible_decision_case",
    "record_decision_outcome",
    "review_decision_case",
    "visible_decision_cases",
]
