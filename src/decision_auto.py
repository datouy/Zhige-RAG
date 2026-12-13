"""Turn an inbound business event into a grounded decision draft."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from src.agent_runs import (
    agent_escalation_chain,
    enforce_agent_request_policy,
    estimate_run_cost,
    finish_agent_run,
    resolve_agent_sla,
    start_agent_run,
)
from src.db.models import DecisionCase, KnowledgeBase, SavedAgent, User
from src.decision_cases import create_decision_case
from src.utils import utcnow


@dataclass
class DecisionDraft:
    evidence: List[Dict[str, Any]]
    options: List[Dict[str, Any]]
    recommendation: str
    decision_basis: str
    risk_level: str
    source: str


def infer_decision_risk(
    text: str, *, amount: Optional[float] = None, decision_type: str = ""
) -> str:
    """Conservative, explainable risk rules before any human review."""
    value = f"{decision_type} {text}".lower()
    critical_terms = (
        "生产变更", "数据库迁移", "删除数据", "安全事件", "合同终止",
        "资金划转", "监管处罚", "停业", "重大事故", "critical",
    )
    high_terms = (
        "合同", "付款", "采购", "退款", "价格", "折扣", "供应商",
        "客户索赔", "权限", "上线", "裁员", "预算",
    )
    if any(term in value for term in critical_terms):
        return "critical"
    admin_limit = float(os.getenv("ZHIGE_DECISION_RISK_CRITICAL_AMOUNT", "500000"))
    high_limit = float(os.getenv("ZHIGE_DECISION_RISK_HIGH_AMOUNT", "50000"))
    if amount is not None and amount >= admin_limit:
        return "critical"
    if any(term in value for term in high_terms) or (
        amount is not None and amount >= high_limit
    ):
        return "high"
    if amount is not None and amount >= 5000:
        return "medium"
    return "low"


def _source_quote(source: Dict[str, Any]) -> str:
    for key in ("snippet", "text", "content", "quote"):
        value = source.get(key)
        if value:
            return re.sub(r"\s+", " ", str(value)).strip()[:1200]
    return ""


def _result_value(result: Any, key: str, default: Any = None) -> Any:
    if isinstance(result, dict):
        return result.get(key, default)
    return getattr(result, key, default)


def generate_decision_draft(
    *,
    user: User,
    question: str,
    event_summary: str = "",
    kb: Optional[KnowledgeBase] = None,
    agent: Optional[SavedAgent] = None,
    amount: Optional[float] = None,
    decision_type: str = "",
    pipeline: Any = None,
    top_k: int = 8,
) -> DecisionDraft:
    """Retrieve policy evidence and produce a recommendation with the RAG stack."""
    if pipeline is None:
        from api.deps import get_runtime_pipeline

        pipeline = get_runtime_pipeline(
            user.id,
            {"id": kb.id, "collection_name": kb.collection_name} if kb else None,
        )
    prompt = question.strip()
    if agent is not None and (agent.instructions or "").strip():
        prompt = (
            f"岗位说明：{agent.instructions.strip()[:3000]}\n"
            f"业务事件：{event_summary.strip()[:4000]}\n"
            f"需要决策：{question.strip()}"
        )
    groups = ["*"]
    if (getattr(user, "department", "") or "").strip():
        groups.append(user.department.strip())
    result = pipeline.answer(
        prompt,
        top_k=top_k,
        user_id=user.id,
        allowed_groups=groups,
    )
    answer = str(_result_value(result, "answer", "") or "").strip()
    sources = list(_result_value(result, "sources", []) or [])
    evidence: List[Dict[str, Any]] = []
    for index, source in enumerate(sources[:30], 1):
        if not isinstance(source, dict):
            continue
        quote = _source_quote(source)
        evidence.append(
            {
                "id": f"rag-{index}",
                "source": source.get("source") or source.get("cite") or f"来源 {index}",
                "citation": source.get("cite") or source.get("source") or "",
                "quote": quote,
                "score": source.get("score"),
                "metadata": source.get("metadata") or {},
                "retrieved_at": utcnow().isoformat(),
                "origin": "knowledge_base",
            }
        )
    if evidence:
        recommendation = answer or "请人工基于下列依据确认业务动作。"
        basis = "\n".join(
            f"[{index}] {item['source']}: {item['quote'][:400]}"
            for index, item in enumerate(evidence[:8], 1)
        )
    else:
        recommendation = (
            "未检索到足够的知识依据。建议转人工补充制度或业务数据后再决策，"
            "不应自动执行。"
        )
        basis = "检索未命中可引用的知识片段。"
    return DecisionDraft(
        evidence=evidence,
        options=[
            {
                "id": "recommended",
                "label": "按知识建议处理",
                "description": recommendation,
                "recommended": True,
            },
            {
                "id": "human_override",
                "label": "人工调整方案",
                "description": "审批人根据未入库的业务信息调整建议并记录理由。",
                "recommended": False,
            },
            {
                "id": "hold",
                "label": "暂缓处理",
                "description": "等待补充材料或跨部门确认。",
                "recommended": False,
            },
        ],
        recommendation=recommendation,
        decision_basis=basis,
        risk_level=infer_decision_risk(
            f"{event_summary} {question}",
            amount=amount,
            decision_type=decision_type,
        ),
        source="rag_pipeline",
    )


def create_decision_from_event(
    db: Session,
    *,
    user: User,
    body: Dict[str, Any],
    pipeline: Any = None,
) -> DecisionCase:
    """Generate and persist a decision case from an inbound event."""
    source_event_id = str(body.get("source_event_id") or "").strip()
    if source_event_id:
        existing = (
            db.query(DecisionCase)
            .filter(DecisionCase.source_event_id == source_event_id)
            .first()
        )
        if existing is not None:
            from src.team_auth import has_role

            if existing.created_by != user.id and not has_role(user, "admin"):
                raise ValueError("该业务事件已被处理")
            return existing

    kb = None
    if body.get("kb_id"):
        kb = db.query(KnowledgeBase).filter(KnowledgeBase.id == body["kb_id"]).first()
    agent = None
    if body.get("agent_id"):
        agent = db.query(SavedAgent).filter(SavedAgent.id == body["agent_id"]).first()
        if agent is not None and kb is None:
            kb = db.query(KnowledgeBase).filter(KnowledgeBase.id == agent.kb_id).first()
        if agent is not None:
            from src.agent_runs import enforce_agent_budget, enforce_digital_employee_policy

            enforce_digital_employee_policy(agent, user)
            enforce_agent_budget(db, agent, user)
    run = None
    if agent is not None:
        enforce_agent_request_policy(
            agent,
            decision_type=str(body.get("decision_type") or ""),
            amount=body.get("amount"),
            action_mode=str(body.get("action_mode") or "assisted"),
            source_channel=str(body.get("source_channel") or "event_api"),
        )
        run = start_agent_run(
            db,
            user=user,
            agent=agent,
            kb_id=kb.id if kb else None,
            input_text=f"{body.get('event_summary') or ''}\n{body.get('question') or ''}",
            trigger_type="decision_intake",
            trigger_ref=source_event_id or None,
            metadata={"decision_type": body.get("decision_type") or "business_event"},
        )
    try:
        draft = generate_decision_draft(
            user=user,
            question=str(body.get("question") or ""),
            event_summary=str(body.get("event_summary") or ""),
            kb=kb,
            agent=agent,
            amount=body.get("amount"),
            decision_type=str(body.get("decision_type") or ""),
            pipeline=pipeline,
            top_k=int(body.get("top_k") or 8),
        )
    except Exception as exc:
        if run is not None:
            try:
                finish_agent_run(
                    db,
                    run=run,
                    events=[],
                    status="failed",
                    error_code="decision_intake_failed",
                    error_summary=f"{type(exc).__name__}: {exc}",
                )
            except Exception:
                db.rollback()
        raise
    risk = str(body.get("risk_level") or draft.risk_level).lower()
    sla_due_at, sla_snapshot = resolve_agent_sla(
        agent,
        risk_level=risk,
        requested_due_at=body.get("sla_due_at"),
    )
    visibility = body.get("visibility") or ("knowledge_base" if kb else "private")
    input_tokens, output_tokens, cost_amount = estimate_run_cost(
        agent,
        f"{body.get('event_summary') or ''}\n{body.get('question') or ''}",
        draft.recommendation,
    )
    requested_action_mode = str(body.get("action_mode") or "assisted")
    cost_budget_amount = body.get("cost_budget_amount")
    if (
        cost_budget_amount is not None
        and float(cost_budget_amount) > 0
        and cost_amount > float(cost_budget_amount)
    ):
        risk = "high"
    if agent is not None:
        from src.agent_runs import _load_dict

        max_cost = float(_load_dict(agent.cost_budget_json).get("max_cost_per_run") or 0.0)
        if max_cost > 0 and cost_amount > max_cost:
            risk = "high"
            requested_action_mode = "manual"
    row = create_decision_case(
        db,
        created_by=user.id,
        assigned_to=body.get("assigned_to"),
        kb_id=kb.id if kb else None,
        agent_id=agent.id if agent else None,
        title=str(body.get("title") or body.get("event_summary") or body.get("question") or "业务决策"),
        decision_type=str(body.get("decision_type") or "business_event"),
        question=str(body.get("question") or ""),
        event_summary=str(body.get("event_summary") or ""),
        risk_level=risk,
        action_mode=(
            "manual"
            if cost_budget_amount is not None and float(cost_budget_amount) > 0 and cost_amount > float(cost_budget_amount)
            else requested_action_mode
        ),
        impact=body.get("impact"),
        evidence=draft.evidence,
        options=draft.options,
        recommendation=draft.recommendation,
        decision_basis=draft.decision_basis,
        requires_approval=bool(body.get("requires_approval", True)),
        sla_due_at=sla_due_at,
        visibility=visibility,
        department=body.get("department") or user.department,
        amount=body.get("amount"),
        currency=str(body.get("currency") or "CNY"),
        cost_budget_amount=cost_budget_amount,
        cost_amount=cost_amount,
        token_usage={
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
        },
        approval_chain=body.get("approval_chain"),
        sla_snapshot=sla_snapshot,
        escalation_chain=body.get("escalation_chain") or agent_escalation_chain(agent),
        source_event_id=source_event_id or None,
        source_channel=str(body.get("source_channel") or "event_api"),
        auto_generated=True,
        execution_adapter=body.get("execution_adapter"),
        execution_payload=body.get("execution_payload"),
        execution_idempotency_key=body.get("idempotency_key"),
    )
    if run is not None:
        finished = finish_agent_run(
            db,
            run=run,
            events=[
                {
                    "event": "done",
                    "data": {
                        "answer": draft.recommendation,
                        "evidence": draft.evidence,
                    },
                }
            ],
            answer=draft.recommendation,
            status="succeeded",
            evidence=draft.evidence,
            ledger_kind="decision_intake",
            case_id=row.id,
        )
        if finished.status == "blocked":
            row.risk_level = "high"
            row.action_mode = "manual"
            db.commit()
            db.refresh(row)
    return row


__all__ = [
    "DecisionDraft",
    "create_decision_from_event",
    "generate_decision_draft",
    "infer_decision_risk",
]
