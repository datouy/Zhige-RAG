"""Minimal cross-agent collaboration for business decisions.

The orchestrator splits an event into a small set of explicit work items,
records every delegation, then gives the responsible human a single synthesized
recommendation. It deliberately caps fan-out and never lets a sub-agent execute
an external action directly.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy.orm import Session

from src.db.models import AgentDelegation, SavedAgent, User
from src.decision_auto import DecisionDraft, generate_decision_draft
from src.utils import utcnow


@dataclass
class WorkItem:
    task: str
    department: str
    agent: SavedAgent


@dataclass
class CollaborationResult:
    draft: DecisionDraft
    delegations: List[AgentDelegation] = field(default_factory=list)
    conflicts: List[Dict[str, Any]] = field(default_factory=list)
    final_owner: Optional[str] = None


def _eligible_agents(
    db: Session, user: User, explicit_ids: Optional[Iterable[str]]
) -> List[SavedAgent]:
    query = db.query(SavedAgent).filter(SavedAgent.status == "active")
    if explicit_ids:
        ids = [str(item) for item in explicit_ids if str(item).strip()][:5]
        if not ids:
            return []
        # Explicit cross-department agents may be shared by an administrator,
        # but normal owners can only use their own agents.
        query = query.filter(SavedAgent.id.in_(ids))
        if not getattr(user, "is_admin", False):
            rows = query.all()
            if any(row.user_id != user.id for row in rows):
                raise ValueError("不能委派给无权访问的数字员工")
        return query.all()
    return (
        query.filter(
            (SavedAgent.user_id == user.id)
            | (SavedAgent.department == (user.department or ""))
        )
        .order_by(SavedAgent.updated_at.desc())
        .limit(3)
        .all()
    )


def build_work_plan(
    db: Session, user: User, *, explicit_agent_ids: Optional[Iterable[str]] = None
) -> List[WorkItem]:
    agents = _eligible_agents(db, user, explicit_agent_ids)
    if not agents:
        return []
    # The first agent owns the integrated recommendation; the other agents
    # receive policy/risk checks rather than autonomous execution.
    tasks = [
        "检索与本问题有关的制度、合同和业务记录，列出可引用依据。",
        "识别金额、合规、交付和跨部门依赖风险，标出不确定项。",
        "检查是否存在可执行的系统动作、人工审批或补偿要求。",
    ]
    items: List[WorkItem] = []
    for index, agent in enumerate(agents[:3]):
        task = tasks[index] if index < len(tasks) else tasks[-1]
        items.append(
            WorkItem(
                task=task,
                department=agent.department or user.department or "",
                agent=agent,
            )
        )
    return items


def collaborate_on_decision(
    db: Session,
    *,
    user: User,
    question: str,
    event_summary: str = "",
    amount: Optional[float] = None,
    decision_type: str = "",
    explicit_agent_ids: Optional[Iterable[str]] = None,
    pipeline: Any = None,
) -> CollaborationResult:
    """Run up to three bounded work items and record each delegation."""
    plan = build_work_plan(db, user, explicit_agent_ids=explicit_agent_ids)
    if not plan:
        draft = generate_decision_draft(
            user=user,
            question=question,
            event_summary=event_summary,
            amount=amount,
            decision_type=decision_type,
            pipeline=pipeline,
        )
        return CollaborationResult(draft=draft, final_owner=user.id)

    # The first agent produces the grounded base draft. This keeps the fallback
    # useful even when secondary agents time out.
    primary = plan[0].agent
    try:
        # generate_decision_draft resolves the KB through the normal permission
        # boundary when it is omitted; passing it would require an extra query.
        draft = generate_decision_draft(
            user=user,
            question=f"{question}\n协作要求：{plan[0].task}",
            event_summary=event_summary,
            agent=primary,
            amount=amount,
            decision_type=decision_type,
            pipeline=pipeline,
        )
    except Exception as exc:  # noqa: BLE001
        draft = DecisionDraft(
            evidence=[],
            options=[],
            recommendation=f"协作主 Agent 未能生成建议：{type(exc).__name__}，请人工处理。",
            decision_basis="主 Agent 执行失败；系统已保留失败状态，未自动执行业务动作。",
            risk_level="high",
            source="multi_agent_fallback",
        )

    delegations: List[AgentDelegation] = []
    findings: List[Dict[str, Any]] = []
    for item in plan:
        delegation = AgentDelegation(
            from_agent_id=primary.id,
            to_agent_id=item.agent.id,
            department=item.department,
            task=item.task,
            status="running",
            created_at=utcnow(),
        )
        db.add(delegation)
        db.flush()
        delegations.append(delegation)
        try:
            result = generate_decision_draft(
                user=user,
                question=f"{question}\n请专门完成：{item.task}",
                event_summary=event_summary,
                agent=item.agent,
                amount=amount,
                decision_type=decision_type,
                pipeline=pipeline,
            )
            delegation.status = "succeeded"
            delegation.output_text = result.recommendation[:16000]
            delegation.completed_at = utcnow()
            findings.append(
                {
                    "agent_id": item.agent.id,
                    "department": item.department,
                    "task": item.task,
                    "recommendation": result.recommendation,
                    "evidence": result.evidence,
                }
            )
            for evidence in result.evidence[:5]:
                enriched = dict(evidence)
                enriched["agent_id"] = item.agent.id
                enriched["delegated_task"] = item.task
                draft.evidence.append(enriched)
        except Exception as exc:  # noqa: BLE001
            delegation.status = "failed"
            delegation.error_summary = f"{type(exc).__name__}: {exc}"[:2000]
            delegation.completed_at = utcnow()
    db.commit()

    # Surface explicit disagreement rather than silently averaging it away.
    conflicts: List[Dict[str, Any]] = []
    for finding in findings:
        text = str(finding["recommendation"] or "").strip()
        for marker in ("不同意", "风险过高", "建议拒绝", "必须转人工", "冲突"):
            if marker in text:
                conflicts.append({"agent_id": finding["agent_id"], "marker": marker, "text": text[:1200]})
                break
    if findings:
        draft.recommendation = (
            f"主 Agent 建议：{draft.recommendation}\n\n"
            "协作意见：\n"
            + "\n".join(
                f"- {item['department'] or item['agent_id']}：{item['recommendation'][:800]}"
                for item in findings
            )
        )[:30000]
        if conflicts:
            draft.risk_level = "high"
            draft.decision_basis = (
                f"{draft.decision_basis}\n\n检测到 Agent 分歧，需人工最终裁决。"
            )
    return CollaborationResult(
        draft=draft,
        delegations=delegations,
        conflicts=conflicts,
        final_owner=user.id,
    )


__all__ = [
    "CollaborationResult",
    "WorkItem",
    "build_work_plan",
    "collaborate_on_decision",
]
