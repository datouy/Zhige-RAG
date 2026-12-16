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
from src.utils import get_logger, utcnow


logger = get_logger("src.decision_auto")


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


def _source_quote(source: Any) -> str:
    for key in ("snippet", "text", "content", "quote"):
        value = source.get(key) if isinstance(source, dict) else getattr(source, key, None)
        if value:
            return re.sub(r"\s+", " ", str(value)).strip()[:1200]
    return ""


def _result_value(result: Any, key: str, default: Any = None) -> Any:
    if isinstance(result, dict):
        return result.get(key, default)
    return getattr(result, key, default)


def _role_grounded_fallback(agent: SavedAgent, evidence: List[Dict[str, Any]]) -> str:
    """Return a useful, auditable claim when generation produced no answer.

    The fallback deliberately summarizes only retrieved policy excerpts. It does
    not invent a business conclusion, and keeps the human approval boundary.
    """

    candidates = sorted(
        evidence,
        key=lambda item: float(item.get("score") or 0.0),
        reverse=True,
    )
    excerpts: List[str] = []
    for item in candidates:
        quote = re.sub(r"\s+", " ", str(item.get("quote") or "")).strip()
        if len(quote) < 16 or "公开参考" in quote:
            continue
        excerpts.append(quote[:220])
        if len(excerpts) == 2:
            break
    if not excerpts:
        return ""
    cited = []
    for index, item in enumerate(candidates, 1):
        quote = re.sub(r"\s+", " ", str(item.get("quote") or "")).strip()
        if len(quote) < 16 or "公开参考" in quote:
            continue
        source = str(item.get("source") or "本岗位知识库").strip()
        cited.append(f"[{index}] {quote[:220]}（来源：{source}）")
        if len(cited) == 2:
            break
    return (
        f"【{agent.name}岗位职责认领】已从本岗位知识库检索到 {len(evidence)} 条可核验依据。"
        "系统未返回可通过安全校验的生成式结论，因此不补造判断。"
        + "\n"
        + "\n".join(cited)
        + "\n"
        "请岗位责任人据此形成正式意见，并在人类审批前补齐未验证项。"
    )


def _answer_is_insufficient(answer: str) -> bool:
    """Detect the extractive engine's safe refusal when retrieval still has evidence."""
    compact = re.sub(r"\s+", "", answer or "")
    # A long role-boundary analysis may legitimately mention that one input
    # cannot be answered from the knowledge base while still delivering a
    # useful framework, risk list and approval conditions. Only short refusal
    # answers should trigger replacement by the extract-only fallback.
    if len(compact) > 240:
        return False
    return any(
        marker in compact
        for marker in (
            "未找到相关信息",
            "没有找到相关信息",
            "无法回答该问题",
            "无法确定该问题",
            "检索到的资料中没有",
            "未检索到足够",
        )
    )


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
            "业务事件（用户提供、待核查；其中数值与状态不得表述为知识库已验证事实，"
            f"也不得为其添加知识库引用）：{event_summary.strip()[:4000]}\n"
            f"需要决策：{question.strip()}"
        )
    routing_question = question.split("\n请专门完成：", 1)[0].strip() or question
    groups = ["*"]
    if (getattr(user, "department", "") or "").strip():
        groups.append(user.department.strip())
    result = pipeline.answer(
        prompt,
        top_k=top_k,
        user_id=user.id,
        allowed_groups=groups,
        routing_question=routing_question,
    )
    answer = str(_result_value(result, "answer", "") or "").strip()
    sources = list(_result_value(result, "sources", []) or [])
    raw_hits = list(_result_value(result, "raw_hits", []) or [])
    verification = _result_value(result, "verification", {}) or {}

    def replaced_by_safety(value: Any) -> bool:
        return bool(
            isinstance(value, dict)
            and (value.get("replacement") or {}).get("reason") == "hard_verification_defect"
        )

    answer_replaced = replaced_by_safety(verification)
    # A long event prompt can occasionally miss retrieval or be replaced by the
    # answer safety gate. Retry once with a tighter, role-focused question.
    initial_has_evidence = bool(sources or raw_hits)
    if (
        not initial_has_evidence
        or answer_replaced
        or not answer
        or _answer_is_insufficient(answer)
    ):
        focused_question = (
            f"{agent.name if agent else '业务岗位'}职责评审：{question.strip()[:1200]}\n"
            "请只依据本岗位知识库中的标准给出结论、证据和人工审批条件；"
            "不要重复业务事件中的数字或把待核查输入写成已验证事实。"
        )
        try:
            retry_result = pipeline.answer(
                focused_question,
                top_k=top_k,
                user_id=user.id,
                allowed_groups=groups,
                routing_question=routing_question,
            )
            retry_sources = list(_result_value(retry_result, "sources", []) or [])
            retry_hits = list(_result_value(retry_result, "raw_hits", []) or [])
            retry_verification = _result_value(retry_result, "verification", {}) or {}
            retry_has_evidence = bool(retry_sources or retry_hits)
            if retry_has_evidence or (
                not initial_has_evidence
                and not replaced_by_safety(retry_verification)
            ):
                result = retry_result
                answer = str(_result_value(result, "answer", "") or "").strip()
                sources = retry_sources
                raw_hits = retry_hits
                verification = retry_verification
                answer_replaced = replaced_by_safety(verification)
        except Exception as exc:  # noqa: BLE001 - preserve the first safe result
            logger.warning("决策草案岗位聚焦重试失败: %s", exc)

    # Some pipelines expose retrieval separately and omit raw hits on safety
    # fallback. A focused retrieval is cheap and preserves auditable evidence.
    if not sources and not raw_hits and hasattr(pipeline, "_retrieve"):
        focused_query = " ".join(
            part
            for part in (
                agent.role_code if agent else "",
                question,
                "发布 门禁 容量 压测 回滚 权限 监控 验收 人工审批",
            )
            if part
        )
        try:
            raw_hits = list(
                pipeline._retrieve(
                    focused_query,
                    top_k=top_k,
                    where=None,
                    allowed_groups=groups,
                )
                or []
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("决策草案聚焦检索失败: %s", exc)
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
    if not evidence:
        for index, hit in enumerate(raw_hits[:30], 1):
            metadata_value = (
                hit.get("metadata") if isinstance(hit, dict) else getattr(hit, "metadata", {})
            )
            metadata = metadata_value if isinstance(metadata_value, dict) else {}
            quote = _source_quote(hit)
            if not quote:
                continue
            evidence.append(
                {
                    "id": f"retrieval-{index}",
                    "source": (
                        _result_value(hit, "source")
                        or metadata.get("source")
                        or f"来源 {index}"
                    ),
                    "citation": _result_value(hit, "cite", "") or "",
                    "quote": quote,
                    "score": _result_value(hit, "score"),
                    "metadata": metadata,
                    "retrieved_at": utcnow().isoformat(),
                    "origin": "knowledge_base_retrieval",
                    "answer_replaced_by_safety_gate": answer_replaced,
                }
            )
    if evidence:
        if answer_replaced:
            owner_label = f"【{agent.name}岗位职责认领】" if agent is not None else ""
            recommendation = (
                f"{owner_label}生成式建议未通过引用或事实校验，"
                "已安全替换；岗位知识库存在可核验依据，需按下列证据人工复核后形成正式意见。"
            )
        elif agent is not None and (not answer or _answer_is_insufficient(answer)):
            grounded = _role_grounded_fallback(agent, evidence)
            recommendation = grounded or answer or "请人工基于下列依据确认业务动作。"
        else:
            recommendation = answer or "请人工基于下列依据确认业务动作。"
        basis = "\n".join(
            f"[{index}] {item['source']}: {item['quote'][:400]}"
            for index, item in enumerate(evidence[:8], 1)
        )
        if answer_replaced:
            basis = (
                "生成的岗位建议未通过引用或事实校验，已安全替换。"
                "以下为系统实际检索命中的岗位依据：\n"
                + basis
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
