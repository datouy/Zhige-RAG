"""Outcome-driven organizational learning."""
from __future__ import annotations

import json
from typing import Any, Dict, List

from sqlalchemy.orm import Session

from src.db.models import (
    DecisionCase,
    KnowledgeGap,
    OrganizationLearning,
)
from src.utils import utcnow


def _load(raw: str | None, default: Any) -> Any:
    try:
        return json.loads(raw or "")
    except (TypeError, ValueError):
        return default


def _upsert(
    db: Session,
    *,
    case_id: str,
    kind: str,
    title: str,
    content: str,
    payload: Dict[str, Any],
) -> OrganizationLearning:
    row = (
        db.query(OrganizationLearning)
        .filter(
            OrganizationLearning.case_id == case_id,
            OrganizationLearning.kind == kind,
        )
        .first()
    )
    if row is None:
        row = OrganizationLearning(
            case_id=case_id,
            kind=kind,
            title=title[:240],
            content=content,
            payload_json=json.dumps(payload, ensure_ascii=False, default=str),
        )
        db.add(row)
    else:
        row.title = title[:240]
        row.content = content
        row.payload_json = json.dumps(payload, ensure_ascii=False, default=str)
        row.status = "proposed"
    return row


def capture_decision_learning(
    db: Session, *, row: DecisionCase, commit: bool = True
) -> Dict[str, Any]:
    """Turn one result into retrospective, eval and rule/gap artefacts."""
    if not row.outcome_status:
        return {"case_id": row.id, "created": 0, "reason": "outcome_not_recorded"}
    evidence = _load(row.evidence_json, [])
    metrics = _load(row.outcome_metrics_json, {})
    created: List[str] = []

    retrospective = (
        f"问题：{row.question}\n"
        f"建议：{row.recommendation or '无'}\n"
        f"结果：{row.outcome_status}\n"
        f"结果说明：{row.outcome_summary or ''}\n"
        f"指标：{json.dumps(metrics, ensure_ascii=False)}\n"
        f"主要依据：{row.decision_basis or '无'}"
    )
    _upsert(
        db,
        case_id=row.id,
        kind="retrospective",
        title=f"复盘：{row.title}",
        content=retrospective,
        payload={
            "decision_type": row.decision_type,
            "risk_level": row.risk_level,
            "outcome_status": row.outcome_status,
            "metrics": metrics,
        },
    )
    created.append("retrospective")

    sample = {
        "question": row.question,
        "decision_type": row.decision_type,
        "risk_level": row.risk_level,
        "evidence": evidence,
        "recommendation": row.recommendation or "",
        "human_note": row.review_note or "",
        "outcome_status": row.outcome_status,
        "outcome_summary": row.outcome_summary or "",
        "metrics": metrics,
        "source_case_id": row.id,
        "generated_at": utcnow().isoformat(),
    }
    _upsert(
        db,
        case_id=row.id,
        kind="eval_sample",
        title=f"决策评估样本：{row.title}",
        content=json.dumps(sample, ensure_ascii=False, indent=2),
        payload=sample,
    )
    created.append("eval_sample")

    needs_revision = row.outcome_status != "succeeded" or int(row.version or 1) > 1
    if needs_revision:
        suggestion = (
            "建议复核该决策类型的规则阈值、审批角色与检索知识。"
            if row.outcome_status != "succeeded"
            else "人类修改过系统建议，建议比较改写前后差异并沉淀为规则示例。"
        )
        _upsert(
            db,
            case_id=row.id,
            kind="rule_revision",
            title=f"规则修订建议：{row.decision_type}",
            content=suggestion,
            payload={
                "decision_type": row.decision_type,
                "before": row.recommendation or "",
                "human_note": row.review_note or "",
                "outcome_summary": row.outcome_summary or "",
            },
        )
        created.append("rule_revision")

    if not evidence or row.outcome_status != "succeeded":
        gap = (
            db.query(KnowledgeGap)
            .filter(
                KnowledgeGap.user_id == row.created_by,
                KnowledgeGap.session_id == f"decision:{row.id}",
                KnowledgeGap.reason == "decision_evidence",
            )
            .first()
        )
        if gap is None:
            gap = KnowledgeGap(
                user_id=row.created_by,
                kb_id=row.kb_id,
                session_id=f"decision:{row.id}",
                query=row.question,
                answer=row.recommendation,
                reason="decision_evidence",
                detail=row.outcome_summary,
                status="open",
            )
            db.add(gap)
        created.append("knowledge_gap")

    if commit:
        db.commit()
    return {"case_id": row.id, "created": len(created), "kinds": created}


def reconcile_organization_learning(db: Session, *, limit: int = 100) -> int:
    rows = (
        db.query(DecisionCase)
        .outerjoin(
            OrganizationLearning,
            OrganizationLearning.case_id == DecisionCase.id,
        )
        .filter(
            DecisionCase.outcome_status.isnot(None),
            OrganizationLearning.id.is_(None),
        )
        .limit(max(1, min(limit, 1000)))
        .all()
    )
    for row in rows:
        capture_decision_learning(db, row=row, commit=False)
    db.commit()
    return len(rows)


def learning_to_dict(row: OrganizationLearning) -> Dict[str, Any]:
    return {
        "id": row.id,
        "case_id": row.case_id,
        "kind": row.kind,
        "title": row.title,
        "content": row.content,
        "status": row.status,
        "payload": _load(row.payload_json, {}),
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


__all__ = [
    "capture_decision_learning",
    "learning_to_dict",
    "reconcile_organization_learning",
]
