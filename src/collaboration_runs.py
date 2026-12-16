"""Durable collaboration DAGs for digital-employee decision work.

The synchronous team endpoint remains useful for interactive demos. This module
adds a database-backed work plan for business events that may pause, resume or
span worker restarts. Worker nodes can run independently, while an optional
manager employee depends on every worker result and synthesizes the final case.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Sequence

from sqlalchemy.orm import Session
from sqlalchemy import or_

from src.agent_orchestration import (
    CollaborationResult,
    build_work_plan,
    collaborate_on_decision,
)
from src.agent_runs import (
    agent_escalation_chain,
    enforce_agent_request_policy,
    enforce_digital_employee_policy,
    link_agent_runs_to_case,
    resolve_agent_sla,
    run_usage_summary,
)
from src.company_workflow import (
    create_company_rework_task,
    parse_task_instruction,
)
from src.db.database import SessionLocal
from src.db.models import (
    AgentDelegation,
    CollaborationRun,
    CollaborationTask,
    DecisionCase,
    SavedAgent,
    User,
)
from src.decision_cases import create_decision_case
from src.utils import utcnow


TERMINAL_STATUSES = {"succeeded", "failed", "cancelled"}
_RISK_ORDER = {"low": 1, "medium": 2, "high": 3, "critical": 4}
_CONFLICT_MARKERS = (
    "不同意",
    "风险过高",
    "建议拒绝",
    "必须转人工",
    "冲突",
    "不具备",
    "阻断",
)


class CollaborationRunError(RuntimeError):
    """Raised when a collaboration work plan cannot be created or advanced."""


def _load(raw: str | None, default: Any) -> Any:
    try:
        value = json.loads(raw or "")
    except (TypeError, ValueError):
        return default
    return value


_TRUNCATION_MARKER = "…[已截断]"


def _truncate_json_strings(value: Any, text_limit: int) -> Any:
    if isinstance(value, str):
        if len(value) <= text_limit:
            return value
        keep = max(0, text_limit - len(_TRUNCATION_MARKER))
        return f"{value[:keep]}{_TRUNCATION_MARKER}"[:text_limit]
    if isinstance(value, list):
        return [_truncate_json_strings(item, text_limit) for item in value]
    if isinstance(value, dict):
        return {
            key: _truncate_json_strings(item, text_limit)
            for key, item in value.items()
        }
    return value


def _limit_json_lists(value: Any, *, list_limit: int, text_limit: int) -> Any:
    if isinstance(value, list):
        return [
            _limit_json_lists(
                item,
                list_limit=list_limit,
                text_limit=text_limit,
            )
            for item in value[:list_limit]
        ]
    if isinstance(value, dict):
        return {
            key: _limit_json_lists(
                item,
                list_limit=list_limit,
                text_limit=text_limit,
            )
            for key, item in value.items()
        }
    return _truncate_json_strings(value, text_limit)


def _dump(value: Any, *, max_chars: int = 64000) -> str:
    """Serialize persisted JSON while always returning a valid JSON string.

    Raw slicing can cut through an object, quote, or escape sequence, making
    ``json.loads`` fall back to an empty value. Any size limit is therefore
    applied to decoded string values first and only drops list items as a last
    resort.
    """
    budget = max(2, int(max_chars))
    encoded = json.dumps(value, ensure_ascii=False, default=str)
    if len(encoded) <= budget:
        return encoded
    decoded = json.loads(encoded)
    for text_limit in (16000, 8000, 4000, 2000, 1000, 500, 250, 125, 64, 32):
        candidate = json.dumps(
            _truncate_json_strings(decoded, text_limit),
            ensure_ascii=False,
            default=str,
        )
        if len(candidate) <= budget:
            return candidate
    for list_limit in (64, 32, 16, 8, 4, 2, 1):
        candidate = json.dumps(
            _limit_json_lists(
                decoded,
                list_limit=list_limit,
                text_limit=32,
            ),
            ensure_ascii=False,
            default=str,
        )
        if len(candidate) <= budget:
            return candidate
    fallback = {
        "truncated": True,
        "original_chars": len(encoded),
        "preview": "",
    }
    if len(json.dumps(fallback, ensure_ascii=False, default=str)) > budget:
        return "{}"
    low, high = 0, min(len(encoded), budget)
    best = "{}"
    while low <= high:
        middle = (low + high) // 2
        fallback["preview"] = encoded[:middle]
        candidate = json.dumps(fallback, ensure_ascii=False, default=str)
        if len(candidate) <= budget:
            best = candidate
            low = middle + 1
        else:
            high = middle - 1
    return best


def _risk_max(*values: Optional[str]) -> str:
    result = "low"
    for value in values:
        candidate = str(value or "low").lower()
        if _RISK_ORDER.get(candidate, 0) > _RISK_ORDER.get(result, 0):
            result = candidate
    return result


def _agent_ids(agents: Sequence[SavedAgent]) -> List[str]:
    return list(dict.fromkeys(agent.id for agent in agents if agent.id))


def _task_dependencies(
    *, position: int, worker_count: int, manager_position: Optional[int]
) -> List[int]:
    if worker_count <= 1:
        return []
    if manager_position is not None and position == manager_position:
        return list(range(worker_count))
    if manager_position is None and position == worker_count - 1:
        return list(range(worker_count - 1))
    return []


def _accessible_agent(db: Session, user: User, agent_id: str) -> SavedAgent:
    agent = db.query(SavedAgent).filter(SavedAgent.id == agent_id).first()
    if agent is None:
        raise CollaborationRunError("数字员工不存在")
    if (
        agent.user_id != user.id
        and (agent.department or "") != (user.department or "")
        and not getattr(user, "is_admin", False)
    ):
        raise CollaborationRunError("无权使用该数字员工")
    return agent


def create_collaboration_run(
    db: Session,
    *,
    user: User,
    title: str,
    question: str,
    event_summary: str = "",
    decision_type: str = "business_event",
    risk_level: str = "medium",
    action_mode: str = "assisted",
    employee_ids: Optional[Iterable[str]] = None,
    manager_agent_id: Optional[str] = None,
    assigned_to: Optional[str] = None,
    amount: Optional[float] = None,
    cost_budget_amount: Optional[float] = None,
    currency: str = "CNY",
    visibility: str = "private",
    department: Optional[str] = None,
    source_channel: str = "decision_collaboration",
    source_event_id: Optional[str] = None,
    approval_chain: Optional[List[Dict[str, Any]]] = None,
    escalation_chain: Optional[List[Dict[str, Any]]] = None,
    requires_approval: bool = True,
    sla_due_at: Optional[datetime] = None,
    execution_adapter: Optional[str] = None,
    execution_payload: Optional[Dict[str, Any]] = None,
    execution_idempotency_key: Optional[str] = None,
) -> CollaborationRun:
    """Persist a small DAG and freeze every policy input it will use."""
    plan = build_work_plan(db, user, explicit_agent_ids=employee_ids)
    if not plan:
        raise CollaborationRunError("没有可用于协作的数字员工")
    if len(plan) > 3:
        raise CollaborationRunError("最多可委派 3 个协作数字员工")

    workers = [item.agent for item in plan]
    manager: Optional[SavedAgent] = None
    if manager_agent_id:
        manager = _accessible_agent(db, user, manager_agent_id)
        if str(manager.status or "").lower() != "active":
            raise CollaborationRunError("经理数字员工未启用")

    for agent in [*workers, *([manager] if manager else [])]:
        enforce_digital_employee_policy(agent, user)
        enforce_agent_request_policy(
            agent,
            decision_type=decision_type,
            amount=amount,
            action_mode=action_mode,
            source_channel=source_channel,
        )

    run = CollaborationRun(
        user_id=user.id,
        assigned_to=assigned_to or user.id,
        manager_agent_id=manager.id if manager else None,
        title=(title or event_summary or "数字员工协作任务").strip()[:200],
        question=(question or "").strip(),
        event_summary=(event_summary or "").strip(),
        decision_type=(decision_type or "business_event").strip()[:80],
        risk_level=(risk_level or "medium").strip().lower(),
        action_mode=(action_mode or "assisted").strip().lower(),
        source_channel=(source_channel or "decision_collaboration").strip()[:40],
        source_event_id=(source_event_id or "").strip()[:128] or None,
        status="pending",
        stage="queued",
        progress=0.0,
        employee_ids_json=_dump(_agent_ids(workers)),
        input_json=_dump(
            {
                "assigned_to": assigned_to or user.id,
                "amount": amount,
                "cost_budget_amount": cost_budget_amount,
                "currency": currency,
                "visibility": visibility,
                "department": department or user.department,
                "approval_chain": approval_chain or [],
                "escalation_chain": escalation_chain or [],
                "requires_approval": requires_approval,
                "sla_due_at": sla_due_at.isoformat() if sla_due_at else None,
                "execution_adapter": execution_adapter,
                "execution_payload": execution_payload or {},
                "execution_idempotency_key": execution_idempotency_key,
            }
        ),
    )
    db.add(run)
    db.flush()

    manager_position = len(plan) if manager else None
    tasks: List[CollaborationTask] = []
    for position, item in enumerate(plan):
        dependencies = _task_dependencies(
            position=position,
            worker_count=len(plan),
            manager_position=manager_position,
        )
        task = CollaborationTask(
            run_id=run.id,
            position=position,
            agent_id=item.agent.id,
            task=item.task,
            dependencies_json=_dump(dependencies),
            status="ready" if not dependencies else "pending",
            max_attempts=2,
        )
        db.add(task)
        tasks.append(task)

    if manager is not None and manager_position is not None:
        manager_task = CollaborationTask(
            run_id=run.id,
            position=manager_position,
            agent_id=manager.id,
            task=(
                "【经理汇总职责】读取全部依赖任务的意见与证据，逐项指出一致结论、"
                "分歧、未验证项和必须人工审批的动作，形成唯一可提交的经理建议。"
            ),
            dependencies_json=_dump(list(range(len(plan)))),
            status="pending",
            max_attempts=2,
        )
        db.add(manager_task)
        tasks.append(manager_task)

    db.commit()
    db.refresh(run)
    return run


def _refresh_readiness(tasks: Sequence[CollaborationTask]) -> None:
    by_position = {int(task.position): task for task in tasks}
    for task in tasks:
        if task.status != "pending":
            continue
        dependency_ids = [int(item) for item in _load(task.dependencies_json, [])]
        dependencies = [by_position.get(item) for item in dependency_ids]
        if any(item is None or item.status in {"failed", "blocked", "cancelled"} for item in dependencies):
            task.status = "blocked"
            task.error_summary = "依赖任务失败或取消"
        elif all(item.status == "succeeded" for item in dependencies if item is not None):
            task.status = "ready"


def _dependency_context(tasks: Sequence[CollaborationTask], task: CollaborationTask) -> str:
    by_position = {int(item.position): item for item in tasks}
    blocks: List[str] = []
    for position in _load(task.dependencies_json, []):
        dependency = by_position.get(int(position))
        if dependency is None or not dependency.output_text:
            continue
        blocks.append(
            f"依赖任务 {dependency.position + 1}（员工 {dependency.agent_id}）：\n"
            f"{dependency.output_text[:5000]}"
        )
    return "\n\n".join(blocks)


def _execute_task(
    db: Session,
    *,
    run: CollaborationRun,
    user: User,
    task: CollaborationTask,
    tasks: Sequence[CollaborationTask],
    pipeline: Any,
) -> CollaborationResult:
    task_metadata, task_instruction = parse_task_instruction(task.task)
    dependency_context = _dependency_context(tasks, task)
    event_summary = run.event_summary
    if dependency_context:
        event_summary = f"{event_summary}\n\n{dependency_context}".strip()
    input_cfg = _load(run.input_json, {})
    problem = run.question
    if dependency_context:
        problem = (
            f"{run.question}\n\n请在你本岗位证据边界内综合以上依赖意见，"
            "明确保留分歧和未验证项。"
        )
    task_override = task_instruction
    if task_metadata:
        task_override = (
            f"【公司四层工作流｜{task_metadata.get('stage')}｜"
            f"{task_metadata.get('level')}｜{task_metadata.get('department_name') or task_metadata.get('department_code')}】\n"
            f"{task_instruction}"
        )
    return collaborate_on_decision(
        db,
        user=user,
        question=problem,
        event_summary=event_summary,
        amount=input_cfg.get("amount"),
        decision_type=str(task_metadata.get("decision_type") or run.decision_type),
        action_mode=run.action_mode,
        source_channel=run.source_channel,
        trigger_ref=f"{run.id}:{task.id}",
        explicit_agent_ids=[task.agent_id],
        task_override=task_override,
        run_metadata={
            "collaboration_run_id": run.id,
            "collaboration_task_id": task.id,
            "dag_dependencies": _load(task.dependencies_json, []),
            "company_stage": task_metadata.get("stage"),
            "company_level": task_metadata.get("level"),
            "department_code": task_metadata.get("department_code"),
        },
        pipeline=pipeline,
    )


def _detect_conflicts(tasks: Sequence[CollaborationTask]) -> List[Dict[str, Any]]:
    result: List[Dict[str, Any]] = []
    for task in tasks:
        if not task.output_text:
            continue
        for marker in _CONFLICT_MARKERS:
            if marker in task.output_text:
                result.append(
                    {
                        "task_id": task.id,
                        "agent_id": task.agent_id,
                        "marker": marker,
                        "text": task.output_text[:1200],
                    }
                )
                break
    return result


def _task_risk(task: CollaborationTask) -> str:
    return "high" if any(marker in (task.output_text or "") for marker in _CONFLICT_MARKERS) else "low"


def _case_sla(
    db: Session,
    *,
    agents: Sequence[SavedAgent],
    risk_level: str,
    requested_due_at: Optional[datetime],
) -> tuple[Optional[datetime], Dict[str, Any]]:
    ranked: List[tuple[datetime, Dict[str, Any]]] = []
    for agent in agents:
        due, snapshot = resolve_agent_sla(
            agent,
            risk_level=risk_level,
            requested_due_at=requested_due_at,
        )
        if due is not None:
            snapshot["employee_name"] = agent.name
            snapshot["agent_id"] = agent.id
            ranked.append((due, snapshot))
    if not ranked:
        return resolve_agent_sla(
            None,
            risk_level=risk_level,
            requested_due_at=requested_due_at,
        )
    due = min(item[0] for item in ranked)
    return due, {
        "source": "collaboration_dag",
        "risk_level": risk_level,
        "due_at": due.isoformat(),
        "members": [item[1] for item in ranked],
    }


def _finalize_run(
    db: Session,
    *,
    run: CollaborationRun,
    user: User,
    tasks: Sequence[CollaborationTask],
    run_ids: List[str],
) -> DecisionCase:
    if run.case_id:
        existing = db.query(DecisionCase).filter(DecisionCase.id == run.case_id).first()
        if existing is not None:
            return existing

    input_cfg = _load(run.input_json, {})
    successful = [task for task in tasks if task.status == "succeeded"]
    company_mode = input_cfg.get("workflow_mode") == "company_hierarchy"
    report_position = int(input_cfg.get("report_position") or -1)
    report_task = next(
        (task for task in successful if int(task.position) == report_position),
        None,
    )
    manager_position = len(tasks) - 1 if run.manager_agent_id else None
    manager_task = next(
        (task for task in successful if task.position == manager_position),
        None,
    )
    worker_tasks = [
        task
        for task in successful
        if (company_mode and task is not report_task)
        or (not company_mode and (manager_position is None or task.position < manager_position))
    ]

    findings: List[Dict[str, Any]] = []
    evidence: List[Dict[str, Any]] = []
    for task in successful:
        task_metadata, task_instruction = parse_task_instruction(task.task)
        task_evidence = _load(task.evidence_json, [])
        for item in task_evidence[:8]:
            if not isinstance(item, dict):
                continue
            enriched = dict(item)
            enriched["agent_id"] = task.agent_id
            enriched["dag_task_id"] = task.id
            enriched["delegated_task"] = task_instruction
            if task_metadata:
                enriched["company_stage"] = task_metadata.get("stage")
                enriched["company_level"] = task_metadata.get("level")
                enriched["department_code"] = task_metadata.get("department_code")
            evidence.append(enriched)
        findings.append(
            {
                "task_id": task.id,
                "agent_id": task.agent_id,
                "task": task_instruction,
                "recommendation": task.output_text or "",
                "evidence_count": len(task_evidence),
                "risk_level": _task_risk(task),
                "company_stage": task_metadata.get("stage"),
                "company_level": task_metadata.get("level"),
                "department_code": task_metadata.get("department_code"),
                "department_name": task_metadata.get("department_name"),
            }
        )

    conflicts = _detect_conflicts(successful)
    worker_summary = "\n".join(
        f"- {item['agent_id']}：{item['recommendation'][:1200]}"
        for item in findings
        if (report_task is None or item["task_id"] != report_task.id)
        and (manager_task is None or item["task_id"] != manager_task.id)
    )
    if company_mode and report_task is not None and report_task.output_text:
        recommendation = (
            "公司四层工作流高管简报：\n"
            f"{report_task.output_text}\n\n"
            f"跨层审计附件：\n{worker_summary}"
        )
    elif manager_task is not None and manager_task.output_text:
        recommendation = (
            f"经理 Agent 汇总：{manager_task.output_text}\n\n协作附件：\n{worker_summary}"
        )
    else:
        recommendation = f"协作汇总：\n{worker_summary}"
    risk_level = _risk_max(run.risk_level, *(item.get("risk_level") for item in findings))
    action_mode = run.action_mode
    if conflicts:
        risk_level = _risk_max(risk_level, "high")
        if action_mode == "auto":
            action_mode = "assisted"
    decision_basis = (
        "由公司四层工作流持久化 DAG 形成：决策层定责、高层设计、中层派发验收、"
        "基层执行，并保留每题独立 AgentRun 与证据。"
        if company_mode
        else "由持久化协作 DAG 形成；每条意见均链接独立 AgentRun 与证据。"
    )
    if conflicts:
        decision_basis += " 检测到风险升级或转人工信号，需人工复核。"

    member_ids = [task.agent_id for task in successful]
    agents = (
        db.query(SavedAgent).filter(SavedAgent.id.in_(member_ids)).all()
        if member_ids
        else []
    )
    requested_due = input_cfg.get("sla_due_at")
    requested_dt = datetime.fromisoformat(requested_due) if requested_due else None
    sla_due_at, sla_snapshot = _case_sla(
        db,
        agents=agents,
        risk_level=risk_level,
        requested_due_at=requested_dt,
    )
    primary_task = report_task if company_mode and report_task is not None else worker_tasks[0]
    primary_agent = db.query(SavedAgent).filter(SavedAgent.id == primary_task.agent_id).first()
    escalation = input_cfg.get("escalation_chain") or agent_escalation_chain(primary_agent)
    usage = run_usage_summary(db, run_ids)
    source_event_id = run.source_event_id
    if not source_event_id:
        source_event_id = f"collaboration:{run.id}"

    case = create_decision_case(
        db,
        created_by=run.user_id,
        assigned_to=run.assigned_to or run.user_id,
        kb_id=primary_agent.kb_id if primary_agent else None,
        agent_id=primary_agent.id if primary_agent else None,
        title=run.title,
        decision_type=run.decision_type,
        question=run.question,
        event_summary=run.event_summary,
        risk_level=risk_level,
        action_mode=action_mode,
        evidence=evidence[:100],
        options=[],
        recommendation=recommendation[:30000],
        decision_basis=decision_basis,
        requires_approval=bool(input_cfg.get("requires_approval", True)),
        sla_due_at=sla_due_at,
        visibility=input_cfg.get("visibility") or "private",
        department=input_cfg.get("department"),
        amount=input_cfg.get("amount"),
        currency=input_cfg.get("currency") or "CNY",
        cost_budget_amount=input_cfg.get("cost_budget_amount"),
        cost_amount=float(usage["cost_amount"]),
        token_usage={
            "input_tokens": usage["input_tokens"],
            "output_tokens": usage["output_tokens"],
            "total_tokens": usage["total_tokens"],
        },
        approval_chain=input_cfg.get("approval_chain") or [],
        sla_snapshot=sla_snapshot,
        escalation_chain=escalation,
        source_event_id=source_event_id,
        source_channel=run.source_channel,
        auto_generated=True,
        execution_adapter=input_cfg.get("execution_adapter"),
        execution_payload=input_cfg.get("execution_payload") or {},
        execution_idempotency_key=input_cfg.get("execution_idempotency_key"),
    )
    link_agent_runs_to_case(db, run_ids=run_ids, case_id=case.id)
    if run_ids:
        db.query(AgentDelegation).filter(AgentDelegation.run_id.in_(run_ids)).update(
            {AgentDelegation.case_id: case.id}, synchronize_session=False
        )
    run.case_id = case.id
    run.conflicts_json = _dump(conflicts)
    output_findings = []
    for item in findings:
        task_text = str(item.get("task") or "")
        recommendation_text = str(item.get("recommendation") or "")
        output_findings.append(
            {
                "task_id": item.get("task_id"),
                "agent_id": item.get("agent_id"),
                "task": task_text[:200],
                "task_truncated": len(task_text) > 200,
                "recommendation": recommendation_text[:300],
                "recommendation_truncated": len(recommendation_text) > 300,
                "evidence_count": item.get("evidence_count"),
                "risk_level": item.get("risk_level"),
                "company_stage": item.get("company_stage"),
                "company_level": item.get("company_level"),
                "department_code": item.get("department_code"),
                "department_name": item.get("department_name"),
            }
        )
    output_conflicts = [
        {
            "task_id": item.get("task_id"),
            "agent_id": item.get("agent_id"),
            "marker": item.get("marker"),
        }
        for item in conflicts
    ]
    output_recommendation = recommendation[:12000]
    run.output_json = _dump(
        {
            "recommendation": output_recommendation,
            "recommendation_truncated": len(recommendation) > len(output_recommendation),
            "manager_agent_id": run.manager_agent_id,
            "findings": output_findings,
            "finding_count": len(findings),
            "evidence_count": len(evidence),
            "conflicts": output_conflicts,
            "conflict_count": len(conflicts),
            "usage": usage,
            "case_id": case.id,
            "risk_level": risk_level,
            "action_mode": action_mode,
            "workflow_mode": "company_hierarchy" if company_mode else "collaboration",
            "report_task_id": report_task.id if report_task is not None else None,
        }
    )
    db.commit()
    return case


def process_collaboration_run(
    db: Session,
    *,
    run_id: str,
    pipeline: Any = None,
    max_steps: Optional[int] = None,
    worker_id: str = "inline",
) -> CollaborationRun:
    """Advance ready DAG nodes and checkpoint after every employee task."""
    run = db.query(CollaborationRun).filter(CollaborationRun.id == run_id).first()
    if run is None:
        raise CollaborationRunError("协作任务不存在")
    if run.status in TERMINAL_STATUSES or run.status == "paused":
        return run

    now = utcnow()
    claimed = (
        db.query(CollaborationRun)
        .filter(
            CollaborationRun.id == run_id,
            CollaborationRun.status.in_(["pending", "running"]),
            or_(
                CollaborationRun.lease_owner.is_(None),
                CollaborationRun.lease_expires_at.is_(None),
                CollaborationRun.lease_expires_at <= now,
                CollaborationRun.lease_owner == worker_id,
            ),
        )
        .update(
            {
                CollaborationRun.lease_owner: worker_id,
                CollaborationRun.lease_expires_at: now + timedelta(minutes=15),
                CollaborationRun.status: "running",
                CollaborationRun.updated_at: now,
            },
            synchronize_session=False,
        )
    )
    db.commit()
    run = db.query(CollaborationRun).filter(CollaborationRun.id == run_id).first()
    if claimed != 1 or run is None:
        return run
    run.started_at = run.started_at or now
    run.stage = "running_tasks"
    # The run lease proves this process now owns recovery. Any task still marked
    # running belonged to a process that exited before checkpointing and must be
    # made claimable again; otherwise dependencies can deadlock with no ready
    # node and the whole run is incorrectly marked as an empty DAG.
    stale_tasks = (
        db.query(CollaborationTask)
        .filter(
            CollaborationTask.run_id == run.id,
            CollaborationTask.status == "running",
        )
        .all()
    )
    for stale in stale_tasks:
        if int(stale.attempts or 0) >= int(stale.max_attempts or 2):
            stale.status = "failed"
            stale.error_summary = "执行进程中断，且已达到最大尝试次数"
            stale.finished_at = utcnow()
        else:
            stale.status = "pending"
            stale.error_summary = "执行进程中断，已由持久任务租约恢复"
    db.commit()

    user = db.query(User).filter(User.id == run.user_id).first()
    if user is None:
        run.status = "failed"
        run.error_code = "collaboration_user_missing"
        run.error_summary = "协作发起用户不存在"
        run.finished_at = utcnow()
        db.commit()
        return run

    processed = 0
    run_ids = []
    try:
        while max_steps is None or processed < max_steps:
            # Pause/cancel requests are written by the API in another session
            # while this worker may still be executing a model call. Reload the
            # durable run state before claiming the next DAG node so an
            # in-flight background task cannot ignore the operator's decision.
            db.refresh(run)
            if run.status in TERMINAL_STATUSES or run.status == "paused":
                return run
            if run.status not in {"pending", "running"}:
                return run

            tasks = (
                db.query(CollaborationTask)
                .filter(CollaborationTask.run_id == run.id)
                .order_by(CollaborationTask.position.asc())
                .all()
            )
            for task in tasks:
                if task.agent_run_id:
                    run_ids.append(task.agent_run_id)
            _refresh_readiness(tasks)
            db.commit()
            task = next((item for item in tasks if item.status == "ready"), None)
            if task is None:
                if all(item.status == "succeeded" for item in tasks):
                    run.stage = "creating_case"
                    run.progress = 0.95
                    db.commit()
                    case = _finalize_run(
                        db,
                        run=run,
                        user=user,
                        tasks=tasks,
                        run_ids=list(dict.fromkeys(run_ids)),
                    )
                    run.status = "succeeded"
                    run.stage = "case_pending_review" if case.status == "pending_review" else case.status
                    run.progress = 1.0
                    run.error_code = None
                    run.error_summary = None
                    run.finished_at = utcnow()
                    run.lease_owner = None
                    run.lease_expires_at = None
                    db.commit()
                    db.refresh(run)
                    return run
                failed = next(
                    (item for item in tasks if item.status in {"failed", "blocked", "cancelled"}),
                    None,
                )
                run.status = "failed"
                run.stage = "task_failed"
                run.error_code = "collaboration_task_failed"
                run.error_summary = (
                    failed.error_summary if failed is not None else "DAG 无可执行节点"
                )
                run.finished_at = utcnow()
                run.lease_owner = None
                run.lease_expires_at = None
                db.commit()
                return run

            task.status = "running"
            task.attempts = int(task.attempts or 0) + 1
            task.started_at = task.started_at or utcnow()
            run.stage = f"employee_{task.position + 1}"
            db.commit()
            try:
                result = _execute_task(
                    db,
                    run=run,
                    user=user,
                    task=task,
                    tasks=tasks,
                    pipeline=pipeline,
                )
                if not result.run_ids:
                    raise CollaborationRunError(
                        result.draft.decision_basis or "数字员工未产生可审计运行记录"
                    )
                # A model call can take long enough for the operator to pause
                # or cancel the run. Reload before checkpointing the result so
                # cancellation is not overwritten and a completed in-flight
                # node is safely recorded before a pause takes effect.
                db.refresh(run)
                db.refresh(task)
                if run.status in TERMINAL_STATUSES or task.status == "cancelled":
                    if run.lease_owner == worker_id:
                        run.lease_owner = None
                        run.lease_expires_at = None
                        db.commit()
                    return run
                task.status = "succeeded"
                task.agent_run_id = result.run_ids[0]
                task.delegation_id = result.delegations[0].id if result.delegations else None
                task.output_text = result.draft.recommendation[:30000]
                task.evidence_json = _dump(result.draft.evidence[:100])
                task.error_summary = None
                task.finished_at = utcnow()
                task_metadata, _task_instruction = parse_task_instruction(task.task)
                rework_review = None
                if task_metadata.get("stage") == "M1":
                    rework_review = create_company_rework_task(
                        db,
                        run=run,
                        review_task=task,
                        tasks=tasks,
                    )
                    if rework_review is not None:
                        run.stage = "company_rework_queued"
                processed += 1
                total_task_count = len(tasks)
                if rework_review is not None:
                    total_task_count = (
                        db.query(CollaborationTask)
                        .filter(CollaborationTask.run_id == run.id)
                        .count()
                    )
                succeeded_count = sum(
                    1 for item in tasks if item.status == "succeeded" or item.id == task.id
                )
                run.progress = min(0.9, succeeded_count / max(1, total_task_count))
                run.lease_expires_at = utcnow() + timedelta(minutes=15)
                db.commit()
            except Exception as exc:  # noqa: BLE001 - persisted for operator retry
                db.rollback()
                run = db.query(CollaborationRun).filter(CollaborationRun.id == run_id).one()
                task = db.query(CollaborationTask).filter(CollaborationTask.id == task.id).one()
                task.status = "failed"
                task.error_summary = f"{type(exc).__name__}: {exc}"[:4000]
                task.finished_at = utcnow()
                run.status = "failed"
                run.stage = "task_failed"
                run.error_code = "collaboration_task_failed"
                run.error_summary = task.error_summary
                run.finished_at = utcnow()
                run.lease_owner = None
                run.lease_expires_at = None
                db.commit()
                return run

        run.status = "running"
        run.stage = "checkpointed"
        run.lease_owner = None
        run.lease_expires_at = None
        db.commit()
        db.refresh(run)
        return run
    finally:
        if run.status not in TERMINAL_STATUSES and run.status != "paused":
            run.lease_owner = None
            run.lease_expires_at = None


def process_due_collaboration_runs(
    *, limit: int = 3, worker_id: str = "workflow-worker"
) -> int:
    """Advance pending/running plans; leases make abandoned runs recoverable."""
    processed = 0
    with SessionLocal() as db:
        now = utcnow()
        rows = (
            db.query(CollaborationRun)
            .filter(
                CollaborationRun.status.in_(["pending", "running"]),
                (CollaborationRun.lease_expires_at.is_(None))
                | (CollaborationRun.lease_expires_at <= now),
            )
            .order_by(CollaborationRun.updated_at.asc())
            .limit(max(1, min(limit, 20)))
            .all()
        )
        run_ids = [row.id for row in rows]
    for run_id in run_ids:
        with SessionLocal() as db:
            row = process_collaboration_run(db, run_id=run_id, worker_id=worker_id)
            if row.status in TERMINAL_STATUSES:
                processed += 1
    return processed


def set_collaboration_run_status(
    db: Session, *, run_id: str, action: str
) -> CollaborationRun:
    run = db.query(CollaborationRun).filter(CollaborationRun.id == run_id).first()
    if run is None:
        raise CollaborationRunError("协作任务不存在")
    action = (action or "").strip().lower()
    if action == "pause":
        if run.status in TERMINAL_STATUSES:
            raise CollaborationRunError("已结束任务不能暂停")
        run.status = "paused"
        run.stage = "paused"
        run.lease_owner = None
        run.lease_expires_at = None
    elif action == "resume":
        if run.status != "paused":
            raise CollaborationRunError("只有已暂停任务可以继续")
        run.status = "pending"
        run.stage = "queued"
    elif action == "cancel":
        if run.status in TERMINAL_STATUSES:
            return run
        run.status = "cancelled"
        run.stage = "cancelled"
        run.finished_at = utcnow()
        run.lease_owner = None
        run.lease_expires_at = None
        for task in db.query(CollaborationTask).filter_by(run_id=run.id).all():
            if task.status not in {"succeeded", "failed"}:
                task.status = "cancelled"
    elif action == "retry":
        if run.status == "cancelled":
            raise CollaborationRunError("已取消任务不能重试")
        failed = db.query(CollaborationTask).filter_by(run_id=run.id, status="failed").all()
        for task in failed:
            if int(task.attempts or 0) >= int(task.max_attempts or 2):
                task.attempts = 0
            task.status = "ready" if not _load(task.dependencies_json, []) else "pending"
            task.error_summary = None
            task.finished_at = None
        run.status = "pending"
        run.stage = "retry_queued"
        run.error_code = None
        run.error_summary = None
        run.finished_at = None
    elif action == "start":
        if run.status in TERMINAL_STATUSES:
            raise CollaborationRunError("已结束任务不能重新启动")
        run.status = "pending"
        run.stage = "queued"
    else:
        raise CollaborationRunError("不支持的任务操作")
    db.commit()
    db.refresh(run)
    return run


def _collaboration_task_to_dict(
    task: CollaborationTask,
    *,
    agent_names: Dict[str, str],
    task_count: int,
    manager_agent_id: Optional[str],
) -> Dict[str, Any]:
    metadata, instruction = parse_task_instruction(task.task)
    if metadata:
        kind = f"{metadata.get('level') or 'employee'}:{metadata.get('stage') or 'task'}"
    else:
        kind = "manager" if task.position == task_count - 1 and manager_agent_id else "worker"
    return {
        "id": task.id,
        "position": task.position,
        "agent_id": task.agent_id,
        "agent_name": agent_names.get(task.agent_id),
        "kind": kind,
        "stage": metadata.get("stage"),
        "level": metadata.get("level"),
        "department_code": metadata.get("department_code"),
        "department_name": metadata.get("department_name"),
        "cycle": metadata.get("cycle"),
        "decision_type": metadata.get("decision_type"),
        "task": instruction,
        "dependencies": _load(task.dependencies_json, []),
        "status": task.status,
        "attempts": task.attempts,
        "max_attempts": task.max_attempts,
        "delegation_id": task.delegation_id,
        "agent_run_id": task.agent_run_id,
        "output_text": task.output_text,
        "evidence": _load(task.evidence_json, []),
        "error_summary": task.error_summary,
        "started_at": task.started_at.isoformat() if task.started_at else None,
        "finished_at": task.finished_at.isoformat() if task.finished_at else None,
    }


def collaboration_run_to_dict(db: Session, run: CollaborationRun) -> Dict[str, Any]:
    tasks = (
        db.query(CollaborationTask)
        .filter(CollaborationTask.run_id == run.id)
        .order_by(CollaborationTask.position.asc())
        .all()
    )
    agent_ids = list(dict.fromkeys(task.agent_id for task in tasks))
    agents = db.query(SavedAgent).filter(SavedAgent.id.in_(agent_ids)).all() if agent_ids else []
    agent_names = {agent.id: agent.name for agent in agents}
    return {
        "id": run.id,
        "user_id": run.user_id,
        "assigned_to": run.assigned_to,
        "case_id": run.case_id,
        "manager_agent_id": run.manager_agent_id,
        "title": run.title,
        "question": run.question,
        "event_summary": run.event_summary,
        "decision_type": run.decision_type,
        "risk_level": run.risk_level,
        "action_mode": run.action_mode,
        "source_channel": run.source_channel,
        "source_event_id": run.source_event_id,
        "status": run.status,
        "stage": run.stage,
        "progress": round(float(run.progress or 0.0), 4),
        "employee_ids": _load(run.employee_ids_json, []),
        "input": _load(run.input_json, {}),
        "output": _load(run.output_json, {}),
        "conflicts": _load(run.conflicts_json, []),
        "error_code": run.error_code,
        "error_summary": run.error_summary,
        "lease_owner": run.lease_owner,
        "created_at": run.created_at.isoformat() if run.created_at else None,
        "updated_at": run.updated_at.isoformat() if run.updated_at else None,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "workflow_mode": _load(run.input_json, {}).get("workflow_mode", "collaboration"),
        "hierarchy": _load(run.input_json, {}).get("departments", []),
        "tasks": [
            _collaboration_task_to_dict(
                task,
                agent_names=agent_names,
                task_count=len(tasks),
                manager_agent_id=run.manager_agent_id,
            )
            for task in tasks
        ],
    }


def collaboration_run_metrics(
    db: Session, *, user_id: Optional[str] = None, days: int = 30
) -> Dict[str, Any]:
    cutoff = utcnow() - timedelta(days=max(1, min(days, 365)))
    query = db.query(CollaborationRun).filter(CollaborationRun.created_at >= cutoff)
    if user_id:
        query = query.filter(CollaborationRun.user_id == user_id)
    runs = query.all()
    durations = [
        (row.finished_at - row.created_at).total_seconds()
        for row in runs
        if row.finished_at is not None and row.created_at is not None
    ]
    case_ids = [row.case_id for row in runs if row.case_id]
    cases = (
        db.query(DecisionCase).filter(DecisionCase.id.in_(case_ids)).all()
        if case_ids
        else []
    )
    statuses: Dict[str, int] = {}
    for row in runs:
        statuses[row.status] = statuses.get(row.status, 0) + 1
    terminal = sum(statuses.get(item, 0) for item in TERMINAL_STATUSES)
    succeeded = statuses.get("succeeded", 0)
    return {
        "window_days": max(1, min(days, 365)),
        "total": len(runs),
        "statuses": statuses,
        "active": statuses.get("pending", 0) + statuses.get("running", 0),
        "paused": statuses.get("paused", 0),
        "succeeded": succeeded,
        "failed": statuses.get("failed", 0),
        "success_rate": round(succeeded / terminal, 4) if terminal else None,
        "avg_progress": round(
            sum(float(row.progress or 0.0) for row in runs) / len(runs), 4
        )
        if runs
        else None,
        "avg_duration_seconds": round(sum(durations) / len(durations), 3)
        if durations
        else None,
        "cases_created": len(cases),
        "business_executions_succeeded": sum(
            1 for row in cases if row.execution_status == "succeeded"
        ),
        "outcomes_recorded": sum(1 for row in cases if row.outcome_status),
        "outcome_success_rate": round(
            sum(1 for row in cases if row.outcome_status == "succeeded")
            / sum(1 for row in cases if row.outcome_status),
            4,
        )
        if any(row.outcome_status for row in cases)
        else None,
    }


__all__ = [
    "CollaborationRunError",
    "collaboration_run_metrics",
    "collaboration_run_to_dict",
    "create_collaboration_run",
    "process_collaboration_run",
    "process_due_collaboration_runs",
    "set_collaboration_run_status",
]
