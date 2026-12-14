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

from src.agent_runs import (
    enforce_agent_request_policy,
    enforce_digital_employee_policy,
    finish_agent_run,
    start_agent_run,
)
from src.db.models import AgentDelegation, KnowledgeBase, SavedAgent, User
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
    run_ids: List[str] = field(default_factory=list)
    conflicts: List[Dict[str, Any]] = field(default_factory=list)
    final_owner: Optional[str] = None


def _eligible_agents(
    db: Session, user: User, explicit_ids: Optional[Iterable[str]]
) -> List[SavedAgent]:
    query = db.query(SavedAgent).filter(SavedAgent.status == "active")
    if explicit_ids:
        # Preserve the user's selection order: the first employee is the main
        # owner and the others are reviewers. SQL IN does not guarantee order.
        ids = list(
            dict.fromkeys(
                str(item).strip()
                for item in explicit_ids
                if str(item).strip()
            )
        )
        if not ids:
            return []
        if len(ids) > 3:
            raise ValueError("最多可委派 3 个协作数字员工")
        # Explicit cross-department agents may be shared by an administrator,
        # but normal owners can only use their own agents.
        query = query.filter(SavedAgent.id.in_(ids))
        rows = query.all()
        if not getattr(user, "is_admin", False):
            if any(row.user_id != user.id for row in rows):
                raise ValueError("不能委派给无权访问的数字员工")
        by_id = {row.id: row for row in rows}
        return [by_id[agent_id] for agent_id in ids if agent_id in by_id]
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
    items: List[WorkItem] = []
    for index, agent in enumerate(agents[:3]):
        items.append(
            WorkItem(
                task=_task_for_agent(agent, index),
                department=agent.department or user.department or "",
                agent=agent,
            )
        )
    return items


def _task_for_agent(agent: SavedAgent, index: int) -> str:
    """Build an explicit claim prompt from the employee's job definition."""

    role_key = f"{agent.role_code or ''} {agent.department or ''}".lower()
    instruction_key = (agent.instructions or "").lower()
    if any(
        term in role_key
        for term in (
            "algorithm",
            "machine-learning",
            "ml-engineer",
            "算法",
            "模型工程",
        )
    ):
        return (
            "【算法职责认领】请核对线上与简单基线、可复现实验、离线指标和分群表现；"
            "明确容量压测、P95 延迟、错误率、监控告警、A/B 分流、漂移监测与回滚门禁。"
            "缺少容量压测、回滚演练或关键评测证据时必须标记未验证，不能签发灰度。"
        )
    if any(term in role_key for term in ("engineering", "architect", "架构", "研发")):
        return (
            "【技术职责认领】请给出容量假设、架构与数据流、SLO 与延迟目标、安全边界、"
            "监控告警、灰度与回滚设计；明确指出尚未验证的压测或回滚项，并提供验证计划。"
        )
    if "product" in role_key or "产品" in role_key:
        return (
            "【产品职责认领】请明确业务目标、受影响用户、量化成功指标、需求边界、"
            "验收标准和发布策略；将容量、权限与回滚证据列为本岗位依赖，不能代替"
            "研发或质量岗位签发发布。"
        )
    if any(
        term in role_key
        for term in (
            "finance",
            "financial",
            "treasury",
            "cfo",
            "财务",
            "资金",
            "预算",
            "procurement",
            "采购",
        )
    ):
        return (
            "【财务风险职责认领】请核对预算上限、单位成本、供应商合同、付款条件、"
            "审批权限和止损/补偿边界；对超出授权或缺少书面依据的事项明确转人工复核，"
            "不得代替业务或技术负责人做发布决定。"
        )
    if any(term in role_key for term in ("quality", "risk", "质量", "风险", "qa")):
        return (
            "【质量职责认领】请审核产品验收标准与技术证据包，逐项判定容量测试、权限审计、"
            "监控告警和回滚演练是否达标；关键证据缺失时明确阻断全量发布并要求复验。"
        )
    # Only use the narrative instructions as a fallback when the structured
    # role code and department do not identify the job.
    if any(term in instruction_key for term in ("架构", "技术方案", "研发交付")):
        return (
            "【技术职责认领】请给出容量假设、架构与数据流、SLO 与延迟目标、安全边界、"
            "监控告警、灰度与回滚设计；明确指出尚未验证的压测或回滚项，并提供验证计划。"
        )
    if any(term in instruction_key for term in ("产品需求", "验收标准")):
        return (
            "【产品职责认领】请明确业务目标、受影响用户、量化成功指标、需求边界、"
            "验收标准和发布策略；将容量、权限与回滚证据列为本岗位依赖，不能代替"
            "研发或质量岗位签发发布。"
        )
    if any(term in instruction_key for term in ("发布门禁", "质量", "风险官")):
        return (
            "【质量职责认领】请审核产品验收标准与技术证据包，逐项判定容量测试、权限审计、"
            "监控告警和回滚演练是否达标；关键证据缺失时明确阻断全量发布并要求复验。"
        )
    fallback = (
        "检索与本问题有关的制度、合同和业务记录，列出可引用依据。",
        "识别金额、合规、交付和跨部门依赖风险，标出不确定项。",
        "检查是否存在可执行的系统动作、人工审批或补偿要求。",
    )
    return fallback[min(max(index, 0), len(fallback) - 1)]


def collaborate_on_decision(
    db: Session,
    *,
    user: User,
    question: str,
    event_summary: str = "",
    amount: Optional[float] = None,
    decision_type: str = "",
    action_mode: str = "assisted",
    source_channel: str = "decision_collaboration",
    trigger_ref: str = "",
    explicit_agent_ids: Optional[Iterable[str]] = None,
    task_override: Optional[str] = None,
    run_metadata: Optional[Dict[str, Any]] = None,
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
    if task_override and str(task_override).strip():
        plan[0].task = str(task_override).strip()[:8000]
        plan = plan[:1]

    primary = plan[0].agent
    delegations: List[AgentDelegation] = []
    findings: List[Dict[str, Any]] = []
    successful: List[tuple[WorkItem, DecisionDraft]] = []
    run_ids: List[str] = []
    for item in plan:
        delegation = AgentDelegation(
            from_agent_id=primary.id if len(plan) > 1 else None,
            to_agent_id=item.agent.id,
            department=item.department,
            task=item.task,
            status="running",
            created_at=utcnow(),
        )
        db.add(delegation)
        db.flush()
        delegations.append(delegation)
        run = None
        try:
            enforce_digital_employee_policy(item.agent, user)
            enforce_agent_request_policy(
                item.agent,
                decision_type=decision_type,
                amount=amount,
                action_mode=action_mode,
                source_channel=source_channel,
            )
            run = start_agent_run(
                db,
                user=user,
                agent=item.agent,
                kb_id=item.agent.kb_id,
                input_text=f"{event_summary}\n{question}\n{item.task}",
                trigger_type="decision_collaboration",
                trigger_ref=trigger_ref or None,
                metadata={
                    "decision_type": decision_type,
                    "delegated_from": primary.id,
                    "task": item.task,
                    **(run_metadata or {}),
                },
            )
            run_ids.append(run.id)
            delegation.run_id = run.id
            agent_kb = (
                db.query(KnowledgeBase)
                .filter(KnowledgeBase.id == item.agent.kb_id)
                .first()
                if item.agent.kb_id
                else None
            )
            result = generate_decision_draft(
                user=user,
                question=f"{question}\n请专门完成：{item.task}",
                event_summary=event_summary,
                kb=agent_kb,
                agent=item.agent,
                amount=amount,
                decision_type=decision_type,
                pipeline=pipeline,
            )
            finished = finish_agent_run(
                db,
                run=run,
                events=[
                    {
                        "event": "done",
                        "data": {
                            "answer": result.recommendation,
                            "evidence": result.evidence,
                        },
                    }
                ],
                answer=result.recommendation,
                status="succeeded",
                evidence=result.evidence,
                ledger_kind="decision_collaboration",
            )
            run = None
            if finished.status != "succeeded":
                delegation.status = "blocked"
                delegation.error_summary = finished.error_summary or finished.error_code
                delegation.completed_at = utcnow()
                continue
            delegation.status = "succeeded"
            delegation.output_text = result.recommendation[:16000]
            delegation.completed_at = utcnow()
            successful.append((item, result))
            findings.append(
                {
                    "agent_id": item.agent.id,
                    "department": item.department,
                    "task": item.task,
                    "recommendation": result.recommendation,
                    "evidence": result.evidence,
                }
            )
        except Exception as exc:  # noqa: BLE001
            if run is not None:
                try:
                    finish_agent_run(
                        db,
                        run=run,
                        events=[],
                        status="failed",
                        error_code="decision_collaboration_failed",
                        error_summary=f"{type(exc).__name__}: {exc}",
                        ledger_kind="decision_collaboration",
                    )
                except Exception:
                    db.rollback()
            delegation.status = "failed"
            delegation.error_summary = f"{type(exc).__name__}: {exc}"[:2000]
            delegation.completed_at = utcnow()
    db.commit()

    if successful:
        draft = successful[0][1]
        # Keep one attributed copy of each employee's evidence.  The primary
        # draft already contains its own evidence, but the case-level evidence
        # list is also the collaboration trace consumed by the API/UI.
        collaborative_evidence: List[Dict[str, Any]] = []
        for item, result in successful:
            for evidence in result.evidence[:5]:
                enriched = dict(evidence)
                enriched["agent_id"] = item.agent.id
                enriched["delegated_task"] = item.task
                collaborative_evidence.append(enriched)
        draft.evidence = collaborative_evidence
    else:
        draft = DecisionDraft(
            evidence=[],
            options=[],
            recommendation="协作数字员工均未能完成岗位任务，请人工处理。",
            decision_basis="系统已保留每个员工的失败状态，未自动执行业务动作。",
            risk_level="high",
            source="multi_agent_fallback",
        )

    # Surface explicit disagreement rather than silently averaging it away.
    conflicts: List[Dict[str, Any]] = []
    for finding in findings:
        text = str(finding["recommendation"] or "").strip()
        for marker in ("不同意", "风险过高", "建议拒绝", "必须转人工", "冲突"):
            if marker in text:
                conflicts.append({"agent_id": finding["agent_id"], "marker": marker, "text": text[:1200]})
                break
    if findings and len(plan) > 1:
        draft.recommendation = (
            f"主 Agent 建议：{draft.recommendation}\n\n"
            "协作意见：\n"
            + "\n".join(
                f"- {item['department'] or item['agent_id']}：{item['recommendation'][:800]}"
                for item in findings
            )
        )[:30000]
    if findings and conflicts:
        draft.risk_level = "high"
        draft.decision_basis = (
            f"{draft.decision_basis}\n\n检测到 Agent 分歧，需人工最终裁决。"
        )
    return CollaborationResult(
        draft=draft,
        delegations=delegations,
        run_ids=run_ids,
        conflicts=conflicts,
        final_owner=user.id,
    )


__all__ = [
    "CollaborationResult",
    "WorkItem",
    "build_work_plan",
    "collaborate_on_decision",
]
