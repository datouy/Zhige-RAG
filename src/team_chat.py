"""Unified digital-employee chat with explicit employee claiming.

The team chat is deliberately separate from the formal decision-case intake.
An ordinary chat may identify likely employees, run their scoped RAG checks and
record auditable claims, but it must not create or execute a business decision.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy.orm import Session

from src.agent_orchestration import _task_for_agent
from src.agent_runs import (
    AgentPolicyError,
    enforce_agent_request_policy,
    enforce_digital_employee_policy,
    finish_agent_run,
    start_agent_run,
)
from src.db.models import AgentDelegation, KnowledgeBase, SavedAgent, User
from src.decision_auto import DecisionDraft, generate_decision_draft
from src.employee_routing import (
    RoutingPlan,
    is_generic_intake_decision_type,
    route_agents,
    score_agent,
)
from src.kb_service import KBError, get_accessible_kb
from src.team_synthesis import EmployeeFinding, ManagerDecision, synthesize
from src.utils import get_logger, utcnow


logger = get_logger("src.team_chat")


@dataclass
class EmployeeClaim:
    agent: SavedAgent
    task: str
    reason: str
    status: str = "claimed"
    answer: str = ""
    evidence: List[Dict[str, Any]] = field(default_factory=list)
    run_id: Optional[str] = None
    delegation_id: Optional[str] = None
    upstream_agent_id: Optional[str] = None
    upstream_agent_name: str = ""
    error: str = ""
    risk_level: str = "medium"


DIRECTORY_PATTERNS = (
    r"(有|列出|看看|显示|介绍|告诉).{0,8}(哪些|什么|多少|所有|全部).{0,8}(数字)?员工",
    r"(数字)?员工.{0,6}(名单|列表|目录|成员)",
    r"(谁|哪些).{0,8}(在线|在岗|可认领|能接手|能处理)",
    r"(团队|数字员工).{0,8}(成员|介绍|概况)",
    r"\b(who|list|show).{0,20}(agents?|employees?|team)\b",
)


def is_employee_directory_query(query: str) -> bool:
    """Return whether the question asks about the employee roster."""
    value = re.sub(r"\s+", "", str(query or "")).lower()
    return any(re.search(pattern, value, flags=re.IGNORECASE) for pattern in DIRECTORY_PATTERNS)


def _accessible_agents(db: Session, user: User) -> List[SavedAgent]:
    """Return active employees the caller may delegate to."""
    query = db.query(SavedAgent).filter(SavedAgent.status == "active")
    if not getattr(user, "is_admin", False):
        query = query.filter(
            (SavedAgent.user_id == user.id)
            | (SavedAgent.department == (user.department or ""))
        )
    rows = query.order_by(SavedAgent.updated_at.desc(), SavedAgent.name.asc()).all()
    accessible: List[SavedAgent] = []
    for row in rows:
        try:
            get_accessible_kb(db, user, row.kb_id, "viewer")
        except KBError:
            logger.warning("数字员工 %s 绑定的知识库不可访问，已跳过", row.id)
            continue
        accessible.append(row)
    return accessible


def _kb_names(db: Session, agents: Iterable[SavedAgent]) -> Dict[str, str]:
    ids = {agent.kb_id for agent in agents if agent.kb_id}
    if not ids:
        return {}
    return {
        row.id: row.name
        for row in db.query(KnowledgeBase).filter(KnowledgeBase.id.in_(ids)).all()
    }


def _employee_payload(agent: SavedAgent, kb_name: str) -> Dict[str, Any]:
    """Expose only the identity and claim scope needed by the team UI."""
    return {
        "id": agent.id,
        "name": agent.name,
        "role_code": agent.role_code or "general",
        "department": agent.department or "",
        "kb_id": agent.kb_id,
        "kb_name": kb_name,
        "status": agent.status or "active",
        "claim_topics": _claim_topics(agent),
    }


def employee_directory(db: Session, user: User) -> Dict[str, Any]:
    agents = _accessible_agents(db, user)
    kb_names = _kb_names(db, agents)
    employees = []
    for agent in agents:
        item = _employee_payload(
            agent, kb_names.get(agent.kb_id or "", "未绑定知识库")
        )
        employees.append(item)
    if not employees:
        answer = "当前没有可用的在岗数字员工。请先在员工管理中创建岗位并绑定知识库。"
    else:
        lines = [f"当前有 {len(employees)} 位在岗数字员工："]
        for index, item in enumerate(employees, 1):
            role = item.get("role_code") or "general"
            department = item.get("department") or "未设部门"
            topics = "、".join(item.get("claim_topics") or []) or "通用资料检索"
            lines.append(
                f"{index}. {item['name']}（{role} · {department}）"
                f"\n   知识库：{item['kb_name']}；可认领：{topics}"
            )
        lines.append(
            "\n直接在下方输入业务问题即可。系统会按岗位范围让员工自动认领；"
            "普通团队问答不会创建正式决策案例，涉及执行时仍需人工审批。"
        )
        answer = "\n".join(lines)
    return {
        "mode": "directory",
        "answer": answer,
        "employees": employees,
        "employee_count": len(employees),
        "claims": [],
        "evidence": [],
        "run_ids": [],
        "final_owner": user.id,
        "requires_human_approval": True,
    }


def _claim_topics(agent: SavedAgent) -> List[str]:
    key = f"{agent.role_code or ''} {agent.department or ''} {agent.name or ''}".lower()
    if any(term in key for term in ("product", "产品", "需求", "运营")):
        return ["业务目标", "用户影响", "成功指标", "灰度验收", "回滚体验"]
    if any(term in key for term in ("algorithm", "算法", "模型", "ml", "ai", "engineer")):
        return ["基线", "离线评测", "线上 A/B", "延迟压测", "监控回滚"]
    if any(term in key for term in ("finance", "财务", "资金", "预算", "采购")):
        return ["预算成本", "合同付款", "审批权限", "补偿止损"]
    if any(term in key for term in ("quality", "质量", "risk", "风险", "qa")):
        return ["发布门禁", "质量证据", "容量审计", "复验与阻断"]
    scope = (agent.scope_json or "").lower()
    topics = [
        item.replace("_", " ")
        for item in re.findall(r'"([a-zA-Z][a-zA-Z0-9_-]{2,40})"', scope)
        if item not in {"departments", "decision_types", "source_channels", "allowed_action_modes"}
    ]
    return topics[:8]


def score_employee(agent: SavedAgent, query: str) -> tuple[int, List[str]]:
    """Compatibility wrapper around the explainable hybrid capability score."""
    routed = score_agent(agent, query)
    return int(round(routed.score)), routed.matches


def select_claiming_agents(
    db: Session,
    user: User,
    query: str,
    *,
    explicit_agent_ids: Optional[Iterable[str]] = None,
    decision_type: str = "business_event",
    action_mode: str = "assisted",
) -> tuple[List[tuple[SavedAgent, int, List[str]]], List[SavedAgent]]:
    agents = _accessible_agents(db, user)
    generic_intake = is_generic_intake_decision_type(decision_type)
    plan = route_agents(
        agents,
        query,
        explicit_agent_ids=explicit_agent_ids,
        decision_type=decision_type,
        action_mode=action_mode,
        allow_generic_intake=generic_intake,
    )
    ranked = [
        (
            item.agent,
            int(round(item.score)),
            item.matches or item.capability_labels or ["岗位能力语义"],
        )
        for item in plan.selected
    ]
    return ranked, agents


def _employee_name(agent: SavedAgent) -> str:
    return str(agent.name or agent.role_code or agent.id)


def _clarification_response(
    db: Session,
    user: User,
    plan: RoutingPlan,
    employees: List[SavedAgent],
) -> Dict[str, Any]:
    kb_names = _kb_names(db, employees)
    employee_payload = [
        _employee_payload(agent, kb_names.get(agent.kb_id or "", "未绑定知识库"))
        for agent in employees
    ]
    question = plan.clarification_question or "请补充业务目标、岗位范围或验收标准。"
    return {
        "mode": "clarification",
        "answer": (
            "当前问题还没有形成足够明确的岗位范围，系统暂未启动数字员工。\n\n"
            f"请先补充：{question}"
        ),
        "employees": employee_payload,
        "employee_count": len(employee_payload),
        "claims": [],
        "collaboration_chain": [],
        "evidence": [],
        "run_ids": [],
        "risk_level": "low",
        "conflicts": [],
        "routing": plan.to_dict(),
        "manager": None,
        "final_owner": user.id,
        "requires_human_approval": True,
    }


def _manager_findings(claims: Iterable[EmployeeClaim]) -> List[EmployeeFinding]:
    return [
        EmployeeFinding(
            agent_id=claim.agent.id,
            agent_name=_employee_name(claim.agent),
            role_code=claim.agent.role_code or "general",
            status=claim.status,
            answer=claim.answer or claim.error,
            evidence=list(claim.evidence),
            risk_level=claim.risk_level,
        )
        for claim in claims
    ]


def _claim_answer(
    claims: List[EmployeeClaim],
    employees: List[SavedAgent],
    manager: Optional[ManagerDecision] = None,
) -> str:
    if not claims:
        if not employees:
            return "当前没有可用的在岗数字员工。请先在员工管理中创建岗位并绑定知识库。"
        names = "、".join(_employee_name(agent) for agent in employees)
        return (
            f"当前在岗员工有：{names}。\n\n"
            "这个问题还没有命中明确的岗位范围。请补充业务目标、模型/评测信息、"
            "预算合同或希望哪位员工处理，系统再让对应员工认领。"
        )
    succeeded = [item for item in claims if item.status == "succeeded"]
    lines: List[str] = []
    if manager is not None:
        lines.extend(
            [
                "【经理汇总】",
                f"裁决：{manager.decision}",
                f"完成状态：{manager.completion_status}",
                f"原因：{manager.reason}",
            ]
        )
        if manager.unresolved_conflicts:
            lines.append(f"待裁决冲突：{len(manager.unresolved_conflicts)} 项")
        if manager.required_approvals:
            lines.append("人工审批：" + "；".join(manager.required_approvals))
        lines.append("")
    lines.append(f"系统已让 {len(claims)} 位数字员工认领，成功形成岗位意见 {len(succeeded)} 份：")
    if len(claims) > 1:
        lines.append(
            "协作链：" + " → ".join(_employee_name(item.agent) for item in claims)
        )
    for item in claims:
        lines.append(f"- {_employee_name(item.agent)}：{item.error or '已认领并完成本岗位知识库检索'}")
    lines.append("\n员工意见按岗位边界保留，未执行任何外部写操作。涉及合同、付款、生产发布或对外承诺时，仍需人工负责人审批。")
    return "\n".join(lines)


def run_team_chat(
    db: Session,
    *,
    user: User,
    query: str,
    event_summary: str = "",
    amount: Optional[float] = None,
    decision_type: str = "business_event",
    action_mode: str = "assisted",
    source_channel: str = "agent_chat",
    session_id: Optional[str] = None,
    explicit_agent_ids: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    """Run one bounded team chat and return claims, evidence and run ids."""
    if is_employee_directory_query(query):
        return employee_directory(db, user)

    employees = _accessible_agents(db, user)
    if not employees:
        return employee_directory(db, user)
    generic_intake = is_generic_intake_decision_type(decision_type)
    plan = route_agents(
        employees,
        query,
        explicit_agent_ids=explicit_agent_ids,
        decision_type=decision_type,
        action_mode=action_mode,
        allow_generic_intake=generic_intake,
    )
    if plan.needs_clarification:
        return _clarification_response(db, user, plan, employees)
    ranked = plan.selected
    claims: List[EmployeeClaim] = []
    evidence: List[Dict[str, Any]] = []
    run_ids: List[str] = []
    risk_levels: List[str] = []
    upstream_agent_id: Optional[str] = None
    upstream_agent_name = ""
    upstream_findings: List[str] = []

    for index, routed in enumerate(ranked):
        agent = routed.agent
        matches = routed.matches or routed.capability_labels
        task = _task_for_agent(agent, index)
        capability_text = "、".join(routed.capability_labels[:3])
        reason = (
            f"混合路由命中：{capability_text or '岗位能力语义'}；"
            + "、".join(matches[:8])
        )
        claim = EmployeeClaim(
            agent=agent,
            task=task,
            reason=reason,
            upstream_agent_id=upstream_agent_id,
            upstream_agent_name=upstream_agent_name,
        )
        claims.append(claim)
        upstream_context = ""
        if upstream_findings:
            upstream_context = (
                "\n【前序员工岗位意见】\n"
                "以下内容仅供交叉核对，不是本岗位知识库证据，不得直接写成已验证事实：\n"
                + "\n".join(upstream_findings[-3:])
                + "\n请仅依据本岗位知识库独立检索，并明确需要上游确认、冲突或跨岗位补充的事项。"
            )
        delegation = AgentDelegation(
            from_agent_id=upstream_agent_id,
            to_agent_id=agent.id,
            department=agent.department or user.department or "",
            task=task,
            status="running",
            created_at=utcnow(),
        )
        db.add(delegation)
        db.flush()
        claim.delegation_id = delegation.id
        run = None
        try:
            enforce_digital_employee_policy(agent, user)
            enforce_agent_request_policy(
                agent,
                decision_type=decision_type,
                amount=amount,
                action_mode=action_mode,
                source_channel=source_channel,
                allow_generic_intake=generic_intake,
            )
            run = start_agent_run(
                db,
                user=user,
                agent=agent,
                kb_id=agent.kb_id,
                input_text=f"{event_summary}\n{query}\n{task}{upstream_context}",
                trigger_type="team_chat_claim",
                trigger_ref=session_id,
                session_id=session_id,
                metadata={
                    "claim_reason": reason,
                    "task": task,
                    "collaborates_from": upstream_agent_id,
                    "route_confidence": plan.confidence,
                    "route_band": routed.band,
                },
            )
            claim.run_id = run.id
            run_ids.append(run.id)
            delegation.run_id = run.id
            kb = db.query(KnowledgeBase).filter(KnowledgeBase.id == agent.kb_id).first()
            if kb is None:
                raise ValueError(f"员工 {_employee_name(agent)} 绑定的知识库不存在")
            from api.deps import get_runtime_pipeline

            pipeline = get_runtime_pipeline(
                user.id,
                {"id": kb.id, "collection_name": kb.collection_name},
            )
            draft: DecisionDraft = generate_decision_draft(
                user=user,
                question=f"{query}\n请专门完成：{task}{upstream_context}",
                event_summary=event_summary,
                kb=kb,
                agent=agent,
                amount=amount,
                decision_type=decision_type,
                pipeline=pipeline,
            )
            finished = finish_agent_run(
                db,
                run=run,
                events=[{"event": "done", "data": {"answer": draft.recommendation, "evidence": draft.evidence}}],
                answer=draft.recommendation,
                status="succeeded",
                evidence=draft.evidence,
                ledger_kind="team_chat_claim",
            )
            run = None
            if finished.status != "succeeded":
                claim.status = "blocked"
                claim.error = finished.error_summary or finished.error_code or "运行被预算或策略阻断"
                delegation.status = "blocked"
                delegation.error_summary = claim.error[:2000]
                delegation.completed_at = utcnow()
                continue
            claim.status = "succeeded"
            claim.answer = draft.recommendation
            claim.evidence = list(draft.evidence or [])
            claim.risk_level = draft.risk_level
            risk_levels.append(draft.risk_level)
            upstream_agent_id = agent.id
            upstream_agent_name = _employee_name(agent)
            upstream_findings.append(
                f"- {upstream_agent_name}：{str(draft.recommendation or '').strip()[:1200]}"
            )
            delegation.status = "succeeded"
            delegation.output_text = draft.recommendation[:16000]
            delegation.completed_at = utcnow()
            for item in claim.evidence:
                enriched = dict(item)
                enriched["agent_id"] = agent.id
                enriched["agent_name"] = _employee_name(agent)
                enriched["agent_role"] = agent.role_code or "general"
                enriched["claimed_task"] = task
                enriched["kb_id"] = kb.id
                enriched["kb_name"] = kb.name
                metadata = dict(enriched.get("metadata") or {})
                metadata["kb_id"] = kb.id
                metadata["kb_name"] = kb.name
                enriched["metadata"] = metadata
                evidence.append(enriched)
        except (AgentPolicyError, KBError, ValueError) as exc:
            claim.status = "blocked"
            claim.error = str(exc)
            delegation.status = "blocked"
            delegation.error_summary = str(exc)[:2000]
            delegation.completed_at = utcnow()
            if run is not None:
                try:
                    finish_agent_run(
                        db,
                        run=run,
                        events=[],
                        status="blocked",
                        error_code="team_chat_claim_blocked",
                        error_summary=str(exc),
                        ledger_kind="team_chat_claim",
                    )
                except Exception:
                    db.rollback()
        except Exception as exc:  # noqa: BLE001
            logger.exception("数字员工 %s 团队认领失败", _employee_name(agent))
            claim.status = "failed"
            claim.error = f"{type(exc).__name__}: {exc}"
            delegation.status = "failed"
            delegation.error_summary = claim.error[:2000]
            delegation.completed_at = utcnow()
            if run is not None:
                try:
                    finish_agent_run(
                        db,
                        run=run,
                        events=[],
                        status="failed",
                        error_code="team_chat_claim_failed",
                        error_summary=claim.error,
                        ledger_kind="team_chat_claim",
                    )
                except Exception:
                    db.rollback()
    db.commit()

    kb_names = _kb_names(db, employees)
    employee_payload = [
        _employee_payload(agent, kb_names.get(agent.kb_id or "", "未绑定知识库"))
        for agent in employees
    ]
    claims_payload = []
    for claim in claims:
        claims_payload.append(
            {
                "agent_id": claim.agent.id,
                "agent_name": _employee_name(claim.agent),
                "role_code": claim.agent.role_code or "general",
                "department": claim.agent.department or "",
                "kb_id": claim.agent.kb_id,
                "kb_name": kb_names.get(claim.agent.kb_id or "", "未绑定知识库"),
                "status": claim.status,
                "claimed": claim.status in {"succeeded", "claimed"},
                "claim_reason": claim.reason,
                "task": claim.task,
                "answer": claim.answer,
                "evidence": claim.evidence,
                "risk_level": claim.risk_level,
                "run_id": claim.run_id,
                "delegation_id": claim.delegation_id,
                "upstream_agent_id": claim.upstream_agent_id,
                "upstream_agent_name": claim.upstream_agent_name,
                "error": claim.error,
            }
        )
    risk_order = {"low": 1, "medium": 2, "high": 3, "critical": 4}
    risk_level = max(risk_levels or ["low"], key=lambda value: risk_order.get(value, 0))
    role_by_id = {agent.id: agent.role_code or "general" for agent in employees}
    required_roles = [role_by_id[agent_id] for agent_id in plan.required_agents if agent_id in role_by_id]
    manager = synthesize(
        findings=_manager_findings(claims),
        required_role_codes=required_roles,
        claim_risk_level=risk_level,
    )
    if manager.unresolved_conflicts:
        risk_level = "high"
    manager_payload = manager.to_dict()
    return {
        "mode": "team_chat",
        "answer": _claim_answer(claims, employees, manager),
        "employees": employee_payload,
        "employee_count": len(employee_payload),
        "claims": claims_payload,
        "collaboration_chain": [
            {
                "stage": index,
                "from_agent_id": claim.upstream_agent_id,
                "from_agent_name": claim.upstream_agent_name,
                "to_agent_id": claim.agent.id,
                "to_agent_name": _employee_name(claim.agent),
                "status": claim.status,
                "delegation_id": claim.delegation_id,
                "run_id": claim.run_id,
            }
            for index, claim in enumerate(claims, 1)
        ],
        "evidence": evidence,
        "run_ids": run_ids,
        "risk_level": risk_level,
        "conflicts": manager.unresolved_conflicts,
        "routing": plan.to_dict(),
        "manager": manager_payload,
        "final_owner": user.id,
        "requires_human_approval": True,
    }


__all__ = [
    "EmployeeClaim",
    "employee_directory",
    "is_employee_directory_query",
    "run_team_chat",
    "score_employee",
    "select_claiming_agents",
]
