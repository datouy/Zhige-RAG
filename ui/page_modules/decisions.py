"""Streamlit decision workbench for the intelligent-organization loop."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict

import streamlit as st

from src.db.database import SessionLocal
from src.db.models import DecisionCase, SavedAgent
from src.decision_auto import create_decision_from_event
from src.decision_cases import (
    DecisionCaseError,
    decision_case_events,
    decision_case_summary,
    decision_case_to_dict,
    decision_quality_metrics,
    record_decision_outcome,
    review_decision_case,
    visible_decision_cases,
)
from src.decision_execution import configured_adapter_names, execute_decision_case
from src.kb_service import list_accessible_kbs
from src.middleware.identity import get_local_user
from src.organization_memory import capture_decision_learning


def _user(db):
    return get_local_user(db)


def _case_label(row: DecisionCase) -> str:
    return f"{row.title} · {row.status} · {row.risk_level} · {row.id[:8]}"


def _render_summary(db, user) -> None:
    rows = visible_decision_cases(db, user).all()
    summary = decision_case_summary(rows)
    metrics = decision_quality_metrics(rows)
    cols = st.columns(6)
    cols[0].metric("案例", summary["total"])
    cols[1].metric("待复核", summary["pending_review"])
    cols[2].metric("超期", summary["overdue"])
    cols[3].metric("已完成", summary["completed"])
    cols[4].metric("结果成功率", "—" if metrics["outcome_success_rate"] is None else f"{metrics['outcome_success_rate']:.1%}")
    cols[5].metric("决策时延", "—" if metrics["median_decision_latency_minutes"] is None else f"{metrics['median_decision_latency_minutes']:.0f} 分")
    with st.expander("决策质量指标", expanded=False):
        st.json(metrics)


def _render_create_forms(db, user, pipeline, cfg) -> None:
    kbs = list_accessible_kbs(db, user)
    kb_options = [("不绑定知识库", None)] + [(f"{kb.name} ({role})", kb.id) for kb, role in kbs]
    agents = db.query(SavedAgent).filter(SavedAgent.status == "active").all()
    agent_options = [("不绑定数字员工", None)] + [(f"{agent.name} ({agent.role_code or 'general'})", agent.id) for agent in agents]

    st.subheader("事件自动生成")
    st.caption("系统自动检索知识库、生成依据与建议，并把案例送入审批链。")
    with st.form("decision_event_intake"):
        event_summary = st.text_area("业务事件", key="decision_event_summary", height=100)
        question = st.text_area("需要决策的问题", key="decision_event_question", height=90)
        c1, c2, c3 = st.columns(3)
        decision_type = c1.text_input("决策类型", "business_event")
        amount = c2.number_input("金额（可选）", min_value=0.0, value=0.0, step=1000.0)
        action_mode = c3.selectbox("执行方式", ["assisted", "manual", "auto", "blocked"], index=0)
        c4, c5, c6 = st.columns(3)
        kb_label = c4.selectbox("知识库", [item[0] for item in kb_options])
        agent_label = c5.selectbox("数字员工", [item[0] for item in agent_options])
        visibility = c6.selectbox("可见范围", ["knowledge_base", "private", "department", "organization"])
        sla_hours = st.number_input("SLA（小时）", min_value=1, max_value=720, value=24)
        use_collaboration = st.checkbox("启用多 Agent 协作（最多 3 个子任务）", value=False)
        submitted = st.form_submit_button("检索并创建案例", type="primary")
    if submitted:
        kb_id = dict(kb_options)[kb_label]
        agent_id = dict(agent_options)[agent_label]
        if not question.strip():
            st.error("决策问题不能为空")
        else:
            try:
                body = {
                    "source_event_id": f"ui-{uuid.uuid4()}",
                    "title": (event_summary.strip()[:200] or "业务事件决策"),
                    "decision_type": decision_type.strip() or "business_event",
                    "question": question.strip(),
                    "event_summary": event_summary.strip(),
                    "kb_id": kb_id,
                    "agent_id": agent_id,
                    "amount": amount or None,
                    "action_mode": action_mode,
                    "visibility": visibility if kb_id else (visibility if visibility != "knowledge_base" else "private"),
                    "sla_due_at": datetime.utcnow() + timedelta(hours=int(sla_hours)),
                    "source_channel": "streamlit_event",
                }
                if use_collaboration:
                    from src.agent_orchestration import collaborate_on_decision
                    from src.decision_cases import create_decision_case

                    ids = [agent_id] if agent_id else []
                    result = collaborate_on_decision(
                        db,
                        user=user,
                        question=question,
                        event_summary=event_summary,
                        amount=amount or None,
                        decision_type=decision_type,
                        explicit_agent_ids=ids,
                        pipeline=pipeline,
                    )
                    draft = result.draft
                    row = create_decision_case(
                        db,
                        created_by=user.id,
                        kb_id=kb_id,
                        agent_id=agent_id,
                        title=body["title"],
                        decision_type=body["decision_type"],
                        question=question,
                        event_summary=event_summary,
                        risk_level=draft.risk_level,
                        action_mode=action_mode,
                        evidence=draft.evidence,
                        options=draft.options,
                        recommendation=draft.recommendation,
                        decision_basis=draft.decision_basis,
                        sla_due_at=body["sla_due_at"],
                        visibility=body["visibility"],
                        department=user.department,
                        amount=amount or None,
                        source_event_id=body["source_event_id"],
                        source_channel="streamlit_multi_agent",
                        auto_generated=True,
                    )
                else:
                    row = create_decision_from_event(db, user=user, body=body, pipeline=pipeline)
                st.success(f"已创建案例 {row.id}")
                st.rerun()
            except Exception as exc:  # noqa: BLE001
                st.error(f"自动生成失败：{exc}")

    with st.expander("手工录入案例", expanded=False):
        with st.form("decision_manual_create"):
            title = st.text_input("标题")
            manual_type = st.text_input("决策类型", "business_exception")
            manual_question = st.text_area("决策问题")
            c1, c2 = st.columns(2)
            risk = c1.selectbox("风险等级", ["low", "medium", "high", "critical"], index=1)
            mode = c2.selectbox("执行方式", ["assisted", "manual", "auto", "blocked"])
            evidence_text = st.text_area("证据 JSON", "[]", height=100)
            options_text = st.text_area("方案 JSON", "[]", height=100)
            recommendation = st.text_area("建议", "")
            manual_submit = st.form_submit_button("创建")
        if manual_submit:
            try:
                from src.decision_cases import create_decision_case

                row = create_decision_case(
                    db,
                    created_by=user.id,
                    title=title,
                    decision_type=manual_type,
                    question=manual_question,
                    risk_level=risk,
                    action_mode=mode,
                    evidence=json.loads(evidence_text or "[]"),
                    options=json.loads(options_text or "[]"),
                    recommendation=recommendation,
                    visibility="private",
                    department=user.department,
                )
                st.success(f"已创建案例 {row.id}")
                st.rerun()
            except Exception as exc:  # noqa: BLE001
                st.error(f"创建失败：{exc}")


def _render_case_actions(db, user, pipeline, row: DecisionCase) -> None:
    payload = decision_case_to_dict(row, db=db, include_events=True)
    c1, c2, c3 = st.columns(3)
    c1.write(f"**状态**：{row.status}")
    c2.write(f"**风险**：{row.risk_level}")
    c3.write(f"**SLA**：{payload.get('sla_due_at') or '未设置'}")
    if payload.get("sla_overdue"):
        st.warning("该案例已超过 SLA")
    st.markdown(f"**问题**：{row.question}")
    if row.event_summary:
        st.info(row.event_summary)
    if row.recommendation:
        st.markdown(f"**建议**：{row.recommendation}")
    if payload["evidence"]:
        with st.expander(f"证据（{len(payload['evidence'])}）", expanded=False):
            for item in payload["evidence"][:20]:
                st.markdown(f"- **{item.get('source') or item.get('citation') or '来源'}**：{item.get('quote') or item.get('snippet') or ''}")
    if row.status in {"pending_review", "changes_requested"}:
        action = st.radio("审批动作", ["approve", "request_changes", "reject"], horizontal=True, key=f"review_action_{row.id}")
        note = st.text_area("审批意见", key=f"review_note_{row.id}")
        if st.button("提交审批", key=f"review_submit_{row.id}", type="primary"):
            try:
                review_decision_case(db, row=row, reviewer=user, action=action, note=note)
                st.success("审批已记录")
                st.rerun()
            except DecisionCaseError as exc:
                st.error(str(exc))
    if row.status == "approved" and row.action_mode in {"auto", "manual"}:
        adapters = configured_adapter_names()
        if adapters:
            adapter = st.selectbox("业务执行适配器", adapters, key=f"adapter_{row.id}")
            if st.button("执行", key=f"execute_{row.id}"):
                try:
                    execute_decision_case(db, row=row, actor_id=user.id, adapter_name=adapter)
                    st.success("执行请求已提交")
                    st.rerun()
                except Exception as exc:  # noqa: BLE001
                    st.error(str(exc))
    if row.status in {"approved", "executing", "failed"}:
        with st.expander("记录业务结果", expanded=False):
            outcome = st.selectbox("结果", ["succeeded", "failed", "inconclusive", "reverted"], key=f"outcome_{row.id}")
            summary = st.text_area("结果说明", key=f"outcome_summary_{row.id}")
            rework = st.number_input("返工次数", min_value=0, value=0, key=f"rework_{row.id}")
            if st.button("保存结果", key=f"outcome_submit_{row.id}"):
                try:
                    record_decision_outcome(
                        db,
                        row=row,
                        outcome_status=outcome,
                        summary=summary,
                        metrics={"rework_count": rework},
                        actor_id=user.id,
                    )
                    capture_decision_learning(db, row=row)
                    st.success("结果与复盘样本已保存")
                    st.rerun()
                except DecisionCaseError as exc:
                    st.error(str(exc))
    with st.expander("案例事件账本", expanded=False):
        st.json(payload.get("events") or decision_case_events(db, row.id))


def page_decisions(pipeline, cfg: Dict[str, Any]) -> None:
    st.header("🧭 决策工作台")
    st.caption("事件 → 知识检索 → 建议 → 多级审批 → 执行 → 结果复盘")
    db = SessionLocal()
    try:
        user = _user(db)
        _render_summary(db, user)
        _render_create_forms(db, user, pipeline, cfg)
        st.divider()
        rows = visible_decision_cases(db, user).order_by(DecisionCase.updated_at.desc()).limit(200).all()
        if not rows:
            st.info("还没有决策案例。")
            return
        selected = st.selectbox("选择案例", [""] + [_case_label(row) for row in rows])
        if selected:
            row = next(row for row in rows if _case_label(row) == selected)
            _render_case_actions(db, user, pipeline, row)
    finally:
        db.close()
