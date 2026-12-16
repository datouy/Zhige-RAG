"""Read model for the functional digital-employee organization.

The organization model and role catalogue are declarative files.  This
service joins them with persisted employees, department knowledge bases and
durable company workflow runs so the UI can show an honest view of who is
actually staffed and which work packages are running.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from src.company_operating_model import (
    MODEL_PATH,
    load_company_model,
    organization_snapshot,
    validate_company_model,
)
from src.db.models import (
    AgentRun,
    CollaborationRun,
    CollaborationTask,
    DecisionApproval,
    DecisionCase,
    KnowledgeBase,
    SavedAgent,
    User,
)
from src.decision_cases import visible_decision_cases
from src.team_auth import ROLE_LEVEL, effective_role
from src.utils import utcnow


CATALOG_PATH = Path(__file__).resolve().parent.parent / "config" / "company_role_catalog.json"
STATUS_PRIORITY = {"active": 0, "paused": 1, "retired": 2}
TERMINAL_RUN_STATUSES = {"succeeded", "failed", "cancelled"}
REVIEW_CASE_STATUSES = {"pending_review", "changes_requested"}
RISK_PRIORITY = {"critical": 0, "high": 1, "medium": 2, "low": 3}
SUMMARY_HEADING_LINES = {
    "任务理解",
    "岗位判断",
    "岗位分析",
    "证据与来源",
    "岗位产出",
    "任务分析",
    "执行过程",
    "工作过程",
    "交付结果",
    "风险提示",
}


def _short_text(value: Any, limit: int = 140) -> str:
    """Return one readable line for an audit summary, never a full prompt."""
    raw = str(value or "").replace("\x00", " ")
    raw = re.sub(r"\[\[COMPANY_WORKFLOW\]\][^\n]*", " ", raw)
    lines: List[str] = []
    for raw_line in raw.splitlines():
        line = " ".join(raw_line.split())
        if not line:
            continue
        # Task dependency headers and workflow tags describe system plumbing,
        # not the work itself. Keep the readable result and drop those IDs.
        line = re.sub(r"^依赖任务\s*\d+\s*[（(].*?[）)]\s*[：:]\s*", "", line)
        line = re.sub(r"^【公司四层工作流[^】]*】\s*", "", line)
        line = re.sub(r"^(?:#{1,6}\s*|[-*]\s+)", "", line)
        line = line.replace("**", "").replace("__", "").replace("`", "")
        line = re.sub(r"\[(?:\d+|[ivxlcdm]+)\]", "", line, flags=re.IGNORECASE)
        line = re.sub(
            r"[（(]\s*员工\s*[0-9a-f-]{8,}\s*[）)]",
            "",
            line,
            flags=re.IGNORECASE,
        )
        line = re.sub(
            r"\b[0-9a-f]{8}-[0-9a-f-]{27,}\b",
            "",
            line,
            flags=re.IGNORECASE,
        )
        line = " ".join(line.split()).strip(" -；，")
        if not line or set(line) <= {"-"}:
            continue
        if line.rstrip("：:") in SUMMARY_HEADING_LINES:
            continue
        lines.append(line)
        combined_length = sum(len(item) for item in lines)
        if combined_length >= limit:
            break
        if combined_length >= 32 and line[-1] in "。！？!?":
            break
    text = " ".join(lines)
    if not text:
        return ""
    if len(text) > limit:
        return text[: limit - 1].rstrip() + "…"
    return text


def _load_json_object(raw: Optional[str]) -> Dict[str, Any]:
    try:
        payload = json.loads(raw or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _load_role_catalog(path: Path = CATALOG_PATH) -> Dict[str, Dict[str, Any]]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return {}
    roles = payload.get("roles") if isinstance(payload, dict) else None
    if not isinstance(roles, dict):
        return {}
    return {
        str(code): dict(value)
        for code, value in roles.items()
        if isinstance(value, dict)
    }


def _accessible_agents(db: Session, user: User) -> List[SavedAgent]:
    query = db.query(SavedAgent)
    if not getattr(user, "is_admin", False):
        query = query.filter(
            or_(
                SavedAgent.user_id == user.id,
                SavedAgent.department == (user.department or ""),
            )
        )
    return query.order_by(SavedAgent.updated_at.desc(), SavedAgent.name.asc()).all()


def _accessible_kbs(db: Session, user: User, kb_ids: Sequence[str], names: Sequence[str]) -> List[KnowledgeBase]:
    id_values = [value for value in dict.fromkeys(kb_ids) if value]
    name_values = [value for value in dict.fromkeys(names) if value]
    if not id_values and not name_values:
        return []
    query = db.query(KnowledgeBase)
    clauses = []
    if id_values:
        clauses.append(KnowledgeBase.id.in_(id_values))
    if name_values:
        clauses.append(
            (KnowledgeBase.user_id == user.id) & (KnowledgeBase.name.in_(name_values))
        )
    if not clauses:
        return []
    return query.filter(or_(*clauses)).all()


def _organization_scope(agent: SavedAgent) -> Dict[str, Any]:
    value = _load_json_object(agent.scope_json).get("organization")
    return value if isinstance(value, dict) else {}


def _matches_organization(agent: SavedAgent, level: str, department_code: str) -> bool:
    org = _organization_scope(agent)
    return (
        str(org.get("level") or "") == level
        and str(org.get("department_code") or "") == department_code
    )


def _agent_sort_key(agent: SavedAgent) -> Tuple[int, float, str]:
    updated = agent.updated_at.timestamp() if getattr(agent, "updated_at", None) else 0.0
    return (
        STATUS_PRIORITY.get(str(agent.status or "").lower(), 9),
        -updated,
        str(agent.name or ""),
    )


def _kb_dict(kb: Optional[KnowledgeBase]) -> Optional[Dict[str, Any]]:
    if kb is None:
        return None
    return {
        "id": kb.id,
        "name": kb.name,
        "collection_name": kb.collection_name,
        "doc_count": int(kb.doc_count or 0),
        "chunk_count": int(kb.chunk_count or 0),
        "updated_at": kb.updated_at.isoformat() if getattr(kb, "updated_at", None) else None,
    }


def _empty_activity() -> Dict[str, Any]:
    return {
        "runs_30d": 0,
        "succeeded_30d": 0,
        "failed_30d": 0,
        "success_rate_30d": None,
        "active_company_tasks": 0,
        "completed_company_tasks": 0,
        "last_active_at": None,
        "cost_30d": 0.0,
        "recent_activity": [],
    }


def _employee_activity(
    db: Session,
    user: User,
    agent_ids: Sequence[str],
    company_run_ids: Sequence[str],
) -> Dict[str, Dict[str, Any]]:
    """Aggregate recent run and live company-task evidence for staff cards."""
    ids = [value for value in dict.fromkeys(agent_ids) if value]
    activity = {agent_id: _empty_activity() for agent_id in ids}
    if not ids:
        return activity

    cutoff = utcnow() - timedelta(days=30)
    run_rows = (
        db.query(
            AgentRun.agent_id,
            AgentRun.status,
            func.count(AgentRun.id),
            func.max(AgentRun.started_at),
            func.coalesce(func.sum(AgentRun.cost_amount), 0.0),
        )
        .filter(
            AgentRun.agent_id.in_(ids),
            AgentRun.user_id == user.id,
            AgentRun.started_at >= cutoff,
        )
        .group_by(AgentRun.agent_id, AgentRun.status)
        .all()
    )
    for agent_id, status, count, last_at, cost in run_rows:
        item = activity.setdefault(agent_id, _empty_activity())
        count_value = int(count or 0)
        status_value = str(status or "").lower()
        item["runs_30d"] += count_value
        item["cost_30d"] = round(float(item.get("cost_30d") or 0.0) + float(cost or 0.0), 6)
        if status_value == "succeeded":
            item["succeeded_30d"] += count_value
        elif status_value == "failed":
            item["failed_30d"] += count_value
        if last_at is not None and (
            item["last_active_at"] is None or last_at > item["last_active_at"]
        ):
            item["last_active_at"] = last_at

    # Recent audit lines make the “最近做了什么” promise on the employee card
    # truthful without exposing system prompts or another user's task text.
    ranked_runs = (
        db.query(
            AgentRun.id.label("id"),
            AgentRun.agent_id.label("agent_id"),
            AgentRun.status.label("status"),
            AgentRun.input_text.label("input_text"),
            AgentRun.started_at.label("started_at"),
            AgentRun.finished_at.label("finished_at"),
            AgentRun.case_id.label("case_id"),
            func.row_number()
            .over(
                partition_by=AgentRun.agent_id,
                order_by=AgentRun.started_at.desc(),
            )
            .label("row_number"),
        )
        .filter(
            AgentRun.agent_id.in_(ids),
            AgentRun.user_id == user.id,
            AgentRun.started_at >= cutoff,
        )
        .subquery()
    )
    recent_rows = (
        db.query(ranked_runs)
        .filter(ranked_runs.c.row_number <= 4)
        .order_by(ranked_runs.c.started_at.desc())
        .all()
    )
    for row in recent_rows:
        item = activity.setdefault(row.agent_id, _empty_activity())
        at = row.finished_at or row.started_at
        summary = _short_text(row.input_text)
        if not summary:
            continue
        item["recent_activity"].append(
            {
                "id": row.id,
                "kind": "agent_run",
                "status": str(row.status or "unknown"),
                "summary": summary,
                "case_id": row.case_id,
                "at": at.isoformat() if at is not None else None,
            }
        )

    if company_run_ids:
        task_rows = (
            db.query(
                CollaborationTask.agent_id,
                CollaborationTask.status,
                func.count(CollaborationTask.id),
            )
            .filter(CollaborationTask.run_id.in_(list(company_run_ids)))
            .group_by(CollaborationTask.agent_id, CollaborationTask.status)
            .all()
        )
        for agent_id, status, count in task_rows:
            item = activity.setdefault(agent_id, _empty_activity())
            count_value = int(count or 0)
            status_value = str(status or "").lower()
            if status_value in {"pending", "ready", "running", "blocked"}:
                item["active_company_tasks"] += count_value
            elif status_value == "succeeded":
                item["completed_company_tasks"] += count_value

    for item in activity.values():
        finished = item["succeeded_30d"] + item["failed_30d"]
        item["success_rate_30d"] = (
            round(item["succeeded_30d"] / finished, 4) if finished else None
        )
        last_at = item.get("last_active_at")
        item["last_active_at"] = last_at.isoformat() if last_at is not None else None
    return activity


def _employee_dict(
    agent: SavedAgent,
    kb: Optional[KnowledgeBase],
    activity: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    return {
        "id": agent.id,
        "name": agent.name,
        "role_code": agent.role_code,
        "department": agent.department or "",
        "status": agent.status or "active",
        "max_steps": int(agent.max_steps or 5),
        "kb_id": agent.kb_id,
        "kb_name": kb.name if kb is not None else None,
        "kb_doc_count": int(kb.doc_count or 0) if kb is not None else 0,
        "kb_chunk_count": int(kb.chunk_count or 0) if kb is not None else 0,
        "updated_at": agent.updated_at.isoformat() if agent.updated_at else None,
        "activity": dict(activity or _empty_activity()),
    }


def _role_entry(
    *,
    role: Mapping[str, Any],
    level_code: str,
    level_meta: Mapping[str, Any],
    department_code: str,
    department_name: str,
    role_names: Mapping[str, str],
    catalog: Mapping[str, Mapping[str, Any]],
    agents: Sequence[SavedAgent],
    kb_by_id: Mapping[str, KnowledgeBase],
    activity_by_agent: Mapping[str, Mapping[str, Any]],
) -> Dict[str, Any]:
    role_code = str(role.get("role_code") or "")
    candidates = sorted(list(agents), key=_agent_sort_key)
    primary = candidates[0] if candidates else None
    employees = [
        _employee_dict(
            agent,
            kb_by_id.get(agent.kb_id or ""),
            activity_by_agent.get(agent.id),
        )
        for agent in candidates
    ]
    catalog_entry = catalog.get(role_code) or {}
    reports_to = str(role.get("reports_to") or "")
    return {
        "role_code": role_code,
        "name": str(role.get("name") or role_code),
        "level": level_code,
        "level_name": str(level_meta.get("name") or level_code),
        "department_code": department_code,
        "department_name": department_name,
        "reports_to": reports_to,
        "reports_to_name": role_names.get(reports_to, reports_to),
        "authority": str(level_meta.get("authority") or ""),
        "must_not": list(level_meta.get("must_not") or []),
        "purpose": str(catalog_entry.get("purpose") or ""),
        "tasks": list(catalog_entry.get("tasks") or []),
        "inputs": list(catalog_entry.get("inputs") or []),
        "outputs": list(catalog_entry.get("outputs") or []),
        "decision_types": list(catalog_entry.get("decision_types") or []),
        "approval": list(catalog_entry.get("approval") or []),
        "exclude": str(catalog_entry.get("exclude") or ""),
        "staffed": primary is not None,
        "status": str(primary.status if primary is not None else "missing"),
        "employee": employees[0] if employees else None,
        "employees": employees,
    }


def _company_runs(db: Session, user: User) -> List[CollaborationRun]:
    query = db.query(CollaborationRun)
    if not getattr(user, "is_admin", False):
        query = query.filter(CollaborationRun.user_id == user.id)
    rows = query.order_by(CollaborationRun.created_at.desc()).limit(300).all()
    return [
        row
        for row in rows
        if _load_json_object(row.input_json).get("workflow_mode") == "company_hierarchy"
    ]


def _cases_for_runs(
    db: Session,
    runs: Sequence[CollaborationRun],
) -> Dict[str, DecisionCase]:
    case_ids = [row.case_id for row in runs if row.case_id]
    if not case_ids:
        return {}
    rows = db.query(DecisionCase).filter(DecisionCase.id.in_(case_ids)).all()
    return {row.id: row for row in rows}


def _run_summaries(
    db: Session,
    runs: Sequence[CollaborationRun],
    cases_by_id: Mapping[str, DecisionCase],
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    run_ids = [row.id for row in runs]
    task_counts: Dict[str, Counter[str]] = {}
    if run_ids:
        rows = (
            db.query(
                CollaborationTask.run_id,
                CollaborationTask.status,
                func.count(CollaborationTask.id),
            )
            .filter(CollaborationTask.run_id.in_(run_ids))
            .group_by(CollaborationTask.run_id, CollaborationTask.status)
            .all()
        )
        for run_id, status, count in rows:
            task_counts.setdefault(run_id, Counter())[str(status or "")] += int(count or 0)

    summaries: List[Dict[str, Any]] = []
    status_counts: Counter[str] = Counter()
    workflow_completed = 0
    awaiting_review = 0
    rejected = 0
    for row in runs:
        counts = task_counts.get(row.id, Counter())
        task_total = sum(counts.values())
        succeeded = counts.get("succeeded", 0)
        active = counts.get("ready", 0) + counts.get("running", 0) + counts.get("pending", 0)
        status = str(row.status or "pending")
        linked_case = cases_by_id.get(row.case_id or "")
        case_status = str(linked_case.status) if linked_case is not None else None
        status_counts[status] += 1
        if status == "succeeded":
            if case_status in REVIEW_CASE_STATUSES:
                awaiting_review += 1
            elif case_status == "rejected":
                rejected += 1
            else:
                workflow_completed += 1
        summaries.append(
            {
                "id": row.id,
                "title": row.title,
                "question": (row.question or "")[:300],
                "status": status,
                "stage": row.stage,
                "progress": round(float(row.progress or 0.0), 4),
                "risk_level": row.risk_level,
                "case_id": row.case_id,
                "case_status": case_status,
                "needs_review": case_status in REVIEW_CASE_STATUSES,
                "task_count": task_total,
                "succeeded_tasks": succeeded,
                "active_tasks": active,
                "created_at": row.created_at.isoformat() if row.created_at else None,
                "updated_at": row.updated_at.isoformat() if row.updated_at else None,
                "finished_at": row.finished_at.isoformat() if row.finished_at else None,
                "error_summary": row.error_summary,
            }
        )
    succeeded_runs = status_counts["succeeded"]
    failed_runs = status_counts["failed"]
    review_count = sum(1 for item in summaries if item["case_status"] in REVIEW_CASE_STATUSES)
    outcome_denominator = succeeded_runs + failed_runs
    metrics = {
        "total": len(runs),
        "active": status_counts["pending"] + status_counts["running"],
        "paused": status_counts["paused"],
        "succeeded": succeeded_runs,
        "failed": failed_runs,
        "cancelled": status_counts["cancelled"],
        "workflow_completed": workflow_completed,
        "awaiting_review": awaiting_review,
        "rejected": rejected,
        "pending_approvals": review_count,
        "success_rate": (
            round(succeeded_runs / outcome_denominator, 4)
            if outcome_denominator
            else None
        ),
        "success_rate_scope": (
            "workflow output succeeded / (succeeded + failed), excluding cancelled; "
            "approval and execution outcomes are tracked separately"
        ),
    }
    return summaries, metrics


def _review_queue(
    db: Session,
    user: User,
    run_summaries: Sequence[Mapping[str, Any]],
) -> List[Dict[str, Any]]:
    """Unified approval inbox across company runs and standalone decisions."""
    cases = (
        visible_decision_cases(db, user)
        .filter(DecisionCase.status.in_(sorted(REVIEW_CASE_STATUSES)))
        .order_by(DecisionCase.updated_at.desc())
        .limit(200)
        .all()
    )
    if not cases:
        return []

    runs_by_case = {
        str(item.get("case_id")): item
        for item in run_summaries
        if item.get("case_id") and item.get("needs_review")
    }
    case_ids = [row.id for row in cases]
    approvals = (
        db.query(DecisionApproval)
        .filter(DecisionApproval.case_id.in_(case_ids))
        .order_by(DecisionApproval.step_index.asc())
        .all()
    )
    approvals_by_case: Dict[str, List[DecisionApproval]] = {}
    for approval in approvals:
        approvals_by_case.setdefault(approval.case_id, []).append(approval)

    role_rank = ROLE_LEVEL.get(effective_role(user), 0)
    is_admin = bool(getattr(user, "is_admin", False)) or effective_role(user) == "admin"
    now = utcnow()
    queue: List[Dict[str, Any]] = []
    for row in cases:
        linked_run = runs_by_case.get(row.id)
        case_approvals = approvals_by_case.get(row.id, [])
        current_index = int(row.current_approval_step or 0)
        current_step = next(
            (item for item in case_approvals if int(item.step_index or 0) == current_index),
            None,
        )
        required_role = str(current_step.required_role if current_step else "editor")
        can_review = bool(role_rank >= ROLE_LEVEL.get(required_role, ROLE_LEVEL["editor"]))
        if can_review and row.risk_level == "critical" and not is_admin:
            can_review = False
        if can_review and row.created_by == user.id and not is_admin:
            can_review = False
        if (
            can_review
            and current_step is not None
            and current_step.assigned_to
            and current_step.assigned_to != user.id
            and not is_admin
        ):
            can_review = False

        try:
            chain = json.loads(row.approval_chain_json or "[]")
        except (TypeError, ValueError, json.JSONDecodeError):
            chain = []
        if not isinstance(chain, list):
            chain = []
        step_meta = next(
            (
                item
                for index, item in enumerate(chain)
                if isinstance(item, dict)
                and int(item.get("step", index) or 0) == current_index
            ),
            {},
        )
        total_steps = max(
            len(chain),
            len(case_approvals),
            1,
        )
        created_at = (
            linked_run.get("created_at")
            if linked_run and linked_run.get("created_at")
            else row.created_at.isoformat() if row.created_at else None
        )
        updated_at = (
            linked_run.get("updated_at")
            if linked_run and linked_run.get("updated_at")
            else row.updated_at.isoformat() if row.updated_at else None
        )
        overdue = bool(row.sla_due_at and row.sla_due_at <= now)
        queue.append(
            {
                "case_id": row.id,
                "run_id": linked_run.get("id") if linked_run else None,
                "title": linked_run.get("title") if linked_run else row.title,
                "question": linked_run.get("question") if linked_run else row.question,
                "status": row.status,
                "risk_level": row.risk_level,
                "source_kind": "company_run" if linked_run else "decision_case",
                "can_review": can_review,
                "created_at": created_at,
                "updated_at": updated_at,
                "sla_due_at": row.sla_due_at.isoformat() if row.sla_due_at else None,
                "sla_overdue": overdue,
                "current_approval_step": current_index,
                "total_approval_steps": total_steps,
                "current_step_label": str(
                    step_meta.get("label")
                    or step_meta.get("name")
                    or ("补充材料" if row.status == "changes_requested" else "人工复核")
                ),
            }
        )

    queue.sort(
        key=lambda item: (
            0 if item.get("sla_overdue") else 1,
            0 if item.get("can_review") else 1,
            RISK_PRIORITY.get(str(item.get("risk_level") or ""), 9),
            str(item.get("sla_due_at") or "9999-12-31"),
            str(item.get("updated_at") or ""),
        )
    )
    return queue


def organization_overview(db: Session, user: User) -> Dict[str, Any]:
    """Return the current functional org chart, staffing and company runs."""
    model = load_company_model(MODEL_PATH)
    model_validation = validate_company_model(model)
    catalog = _load_role_catalog()
    snapshot = organization_snapshot(model)
    levels = [dict(item) for item in model.get("levels") or [] if isinstance(item, dict)]
    level_by_code = {str(item.get("code") or ""): item for item in levels}
    departments = [
        dict(item)
        for item in model.get("departments") or []
        if isinstance(item, dict) and item.get("code")
    ]
    department_by_code = {str(item["code"]): item for item in departments}
    model_roles = list(snapshot.get("roles") or [])
    role_names: Dict[str, str] = {
        str(item.get("role_code") or ""): str(item.get("name") or item.get("role_code") or "")
        for item in model_roles
    }

    all_agents = _accessible_agents(db, user)
    company_runs = _company_runs(db, user)
    company_run_ids = [row.id for row in company_runs]
    cases_by_id = _cases_for_runs(db, company_runs)
    activity_by_agent = _employee_activity(
        db,
        user,
        [agent.id for agent in all_agents],
        company_run_ids,
    )
    valid_agents: Dict[str, List[SavedAgent]] = {}
    unmodeled: List[Dict[str, Any]] = []
    for agent in all_agents:
        role_code = str(agent.role_code or "").strip()
        model_role = next(
            (item for item in model_roles if str(item.get("role_code") or "") == role_code),
            None,
        )
        if model_role is None:
            if str(agent.status or "").lower() != "retired":
                unmodeled.append(
                    {
                        "id": agent.id,
                        "name": agent.name,
                        "role_code": role_code or None,
                        "status": agent.status or "unknown",
                        "reason": "不在当前公司组织模型中",
                    }
                )
            continue
        expected_department = str(
            model_role.get("department_code") or model_role.get("department") or ""
        )
        expected_level = str(model_role.get("level") or "")
        if not _matches_organization(agent, expected_level, expected_department):
            if str(agent.status or "").lower() != "retired":
                unmodeled.append(
                    {
                        "id": agent.id,
                        "name": agent.name,
                        "role_code": role_code,
                        "status": agent.status or "unknown",
                        "reason": "岗位缺少或错配组织关系元数据",
                    }
                )
            continue
        valid_agents.setdefault(role_code, []).append(agent)

    requested_department_names = [
        f"{item.get('name') or item.get('code')}知识库" for item in departments
    ]
    kb_rows = _accessible_kbs(
        db,
        user,
        [agent.kb_id or "" for items in valid_agents.values() for agent in items],
        requested_department_names,
    )
    kb_by_id = {row.id: row for row in kb_rows}
    kb_by_name = {row.name: row for row in kb_rows}

    def build_role(role: Mapping[str, Any]) -> Dict[str, Any]:
        role_code = str(role.get("role_code") or "")
        level_code = str(role.get("level") or "")
        department_code = str(
            role.get("department_code") or role.get("department") or ""
        )
        department_name = str(
            department_by_code.get(department_code, {}).get("name") or department_code
        )
        return _role_entry(
            role=role,
            level_code=level_code,
            level_meta=level_by_code.get(level_code, {}),
            department_code=department_code,
            department_name=department_name,
            role_names=role_names,
            catalog=catalog,
            agents=valid_agents.get(role_code, []),
            kb_by_id=kb_by_id,
            activity_by_agent=activity_by_agent,
        )

    decision_model = dict(model.get("decision_body") or {})
    decision_model.setdefault("level", "decision")
    decision_model.setdefault("department_code", decision_model.get("department") or "strategy_pmo")
    decision_role = build_role(decision_model)
    decision_role.update(
        {
            "responsibilities": list(decision_model.get("responsibilities") or []),
            "required_outputs": list(decision_model.get("required_outputs") or []),
        }
    )

    department_payloads: List[Dict[str, Any]] = []
    department_status: Dict[str, bool] = {}
    for department in departments:
        code = str(department["code"])
        name = str(department.get("name") or code)
        level_roles = department.get("level_roles") or {}
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for level_code in ("executive", "middle", "worker"):
            entries = []
            for raw_role in level_roles.get(level_code) or []:
                if not isinstance(raw_role, dict) or not raw_role.get("role_code"):
                    continue
                role = dict(raw_role)
                role["level"] = level_code
                role["department_code"] = code
                entries.append(build_role(role))
            grouped[level_code] = entries
        all_entries = [
            entry
            for level_code in ("executive", "middle", "worker")
            for entry in grouped.get(level_code, [])
        ]
        kb = kb_by_name.get(f"{name}知识库")
        if kb is None:
            kb = next(
                (
                    kb_by_id.get(entry["employee"]["kb_id"] or "")
                    for entry in all_entries
                    if entry.get("employee") and entry["employee"].get("kb_id")
                ),
                None,
            )
        staffed_count = sum(1 for entry in all_entries if entry.get("staffed"))
        active_count = sum(
            1 for entry in all_entries if str(entry.get("status") or "") == "active"
        )
        is_ready = staffed_count == len(all_entries) and active_count == len(all_entries)
        department_status[code] = is_ready
        department_payloads.append(
            {
                "code": code,
                "name": name,
                "mission": str(department.get("mission") or ""),
                "role_count": len(all_entries),
                "staffed_roles": staffed_count,
                "active_roles": active_count,
                "ready": is_ready,
                "knowledge_base": _kb_dict(kb),
                "executive": grouped.get("executive") or [],
                "middle": grouped.get("middle") or [],
                "worker": grouped.get("worker") or [],
            }
        )

    role_entries: List[Dict[str, Any]] = [decision_role]
    for department in department_payloads:
        for level_code in ("executive", "middle", "worker"):
            role_entries.extend(department.get(level_code) or [])

    employees: List[Dict[str, Any]] = []
    for role_entry in role_entries:
        for employee in role_entry.get("employees") or []:
            employees.append(
                {
                    **employee,
                    "role_name": role_entry.get("name"),
                    "role_code": role_entry.get("role_code"),
                    "level": role_entry.get("level"),
                    "level_name": role_entry.get("level_name"),
                    "department_code": role_entry.get("department_code"),
                    "department_name": role_entry.get("department_name"),
                    "reports_to": role_entry.get("reports_to"),
                    "reports_to_name": role_entry.get("reports_to_name"),
                    "purpose": role_entry.get("purpose"),
                    "tasks": list(role_entry.get("tasks") or []),
                    "inputs": list(role_entry.get("inputs") or []),
                    "outputs": list(role_entry.get("outputs") or []),
                    "responsibilities": list(role_entry.get("responsibilities") or []),
                    "required_outputs": list(role_entry.get("required_outputs") or []),
                    "authority": role_entry.get("authority"),
                    "must_not": list(role_entry.get("must_not") or []),
                    "approval": list(role_entry.get("approval") or []),
                    "exclude": role_entry.get("exclude"),
                }
            )

    level_payloads: List[Dict[str, Any]] = []
    for level in sorted(levels, key=lambda item: -int(item.get("rank") or 0)):
        code = str(level.get("code") or "")
        entries = [entry for entry in role_entries if entry.get("level") == code]
        level_payloads.append(
            {
                "code": code,
                "name": str(level.get("name") or code),
                "rank": int(level.get("rank") or 0),
                "authority": str(level.get("authority") or ""),
                "must_not": list(level.get("must_not") or []),
                "role_count": len(entries),
                "staffed_roles": sum(1 for entry in entries if entry.get("staffed")),
                "active_roles": sum(
                    1 for entry in entries if str(entry.get("status") or "") == "active"
                ),
            }
        )

    missing_role_codes = [
        entry["role_code"]
        for entry in role_entries
        if not entry.get("staffed")
    ]
    duplicate_role_codes = [
        entry["role_code"]
        for entry in role_entries
        if len(entry.get("employees") or []) > 1
    ]
    run_summaries, run_metrics = _run_summaries(db, company_runs, cases_by_id)
    approval_queue = _review_queue(db, user, run_summaries)
    actionable_approvals = sum(
        1 for item in approval_queue if item.get("can_review")
    )
    roles_by_level = Counter(entry.get("level") for entry in role_entries)
    active_employees = [
        agent
        for agents in valid_agents.values()
        for agent in agents
        if str(agent.status or "").lower() == "active"
    ]
    paused_employees = [
        agent
        for agents in valid_agents.values()
        for agent in agents
        if str(agent.status or "").lower() == "paused"
    ]

    company = dict(model.get("company") or {})
    return {
        "generated_at": utcnow().isoformat(),
        "company": {
            "code": company.get("code"),
            "name": company.get("name"),
            "operating_principle": company.get("operating_principle"),
            "customer_role": company.get("customer_role"),
            "human_governance_rule": company.get("human_governance_rule"),
        },
        "model": {
            "schema_version": model.get("schema_version"),
            "valid": bool(model_validation.get("ok")),
            "errors": list(model_validation.get("errors") or []),
            "warnings": list(model_validation.get("warnings") or []),
            "work_package_policy": dict(model.get("work_package_policy") or {}),
            "status_model": dict(model.get("status_model") or {}),
            "acceptance": dict(model.get("acceptance") or {}),
        },
        "summary": {
            "total_roles": len(role_entries),
            "staffed_roles": len(role_entries) - len(missing_role_codes),
            "active_roles": sum(
                1 for entry in role_entries if str(entry.get("status") or "") == "active"
            ),
            "missing_roles": len(missing_role_codes),
            "missing_role_codes": missing_role_codes,
            "duplicate_roles": len(duplicate_role_codes),
            "duplicate_role_codes": duplicate_role_codes,
            "department_count": len(departments),
            "ready_departments": sum(1 for ready in department_status.values() if ready),
            "active_employees": len(active_employees),
            "paused_employees": len(paused_employees),
            "unmodeled_employees": len(unmodeled),
            "role_counts": dict(roles_by_level),
            "knowledge_bases": sum(1 for item in department_payloads if item.get("knowledge_base")),
            "company_runs": run_metrics,
            "pending_approvals": actionable_approvals,
            "pending_approval_items": len(approval_queue),
        },
        "levels": level_payloads,
        "decision_body": decision_role,
        "departments": department_payloads,
        "roles": role_entries,
        "employees": employees,
        "approval_queue": approval_queue,
        "unmodeled_employees": unmodeled,
        "recent_runs": run_summaries[:20],
    }


__all__ = ["organization_overview"]
