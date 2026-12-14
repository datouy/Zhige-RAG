"""Digital-employee run ledger, budget enforcement and operating metrics."""
from __future__ import annotations

import json
import math
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import func
from sqlalchemy.orm import Session

from src.db.models import AgentRun, CostLedger, SavedAgent, User
from src.employee_routing import is_generic_intake_decision_type
from src.utils import utcnow


class AgentPolicyError(RuntimeError):
    """Digital-employee policy prevents a run."""


def _load_dict(raw: Optional[str]) -> Dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _load_list(raw: Optional[str]) -> List[Any]:
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []


def estimate_tokens(text: str) -> int:
    try:
        import tiktoken

        return len(tiktoken.get_encoding("cl100k_base").encode(text or ""))
    except Exception:
        value = str(text or "")
        chinese = sum(1 for char in value if "\u4e00" <= char <= "\u9fff")
        return chinese + max(0, (len(value) - chinese + 3) // 4)


def _period_start(period: str, now: datetime) -> datetime:
    zone = ZoneInfo(os.getenv("ZHIGE_TIMEZONE", "Asia/Shanghai"))
    local_now = now.replace(tzinfo=timezone.utc).astimezone(zone)
    if period == "daily":
        start = datetime(local_now.year, local_now.month, local_now.day, tzinfo=zone)
    elif period == "weekly":
        start_date = local_now - timedelta(days=local_now.weekday())
        start = datetime(start_date.year, start_date.month, start_date.day, tzinfo=zone)
    else:
        start = datetime(local_now.year, local_now.month, 1, tzinfo=zone)
    return start.astimezone(timezone.utc).replace(tzinfo=None)


def _budget_usage(
    db: Session, *, agent_id: Optional[str], user_id: str, since: datetime
) -> tuple[int, float]:
    query = db.query(
        func.coalesce(func.sum(CostLedger.total_tokens), 0),
        func.coalesce(func.sum(CostLedger.cost_amount), 0.0),
    ).filter(CostLedger.created_at >= since, CostLedger.user_id == user_id)
    if agent_id:
        query = query.filter(CostLedger.agent_id == agent_id)
    tokens, cost = query.one()
    return int(tokens or 0), float(cost or 0.0)


def enforce_digital_employee_policy(agent: Optional[SavedAgent], user: User) -> None:
    if agent is None:
        return
    if (agent.status or "active") != "active":
        raise AgentPolicyError("数字员工当前不在可运行状态")
    shift = _load_dict(agent.shift_json)
    windows = shift.get("windows") or []
    if shift.get("enforced") and windows:
        now = datetime.now(ZoneInfo(os.getenv("ZHIGE_TIMEZONE", "Asia/Shanghai")))
        weekday = now.isoweekday()
        clock = now.strftime("%H:%M")
        on_shift = any(
            weekday in set(window.get("weekdays") or [1, 2, 3, 4, 5])
            and str(window.get("start") or "00:00") <= clock <= str(window.get("end") or "23:59")
            for window in windows
            if isinstance(window, dict)
        )
        if not on_shift:
            raise AgentPolicyError("数字员工不在当前班次")
    scope = _load_dict(agent.scope_json)
    departments = [str(item) for item in (scope.get("departments") or [])]
    if departments and (user.department or "") not in departments:
        raise AgentPolicyError("当前用户部门不在数字员工服务范围内")


def enforce_agent_request_policy(
    agent: Optional[SavedAgent],
    *,
    decision_type: str = "",
    amount: Optional[float] = None,
    action_mode: str = "",
    source_channel: str = "",
    allow_generic_intake: bool = False,
) -> None:
    """Apply the employee's structured job scope to a concrete request."""
    if agent is None:
        return
    scope = _load_dict(agent.scope_json)
    task_types = scope.get("decision_types") or scope.get("task_types") or []
    if isinstance(task_types, str):
        task_types = [task_types]
    allowed_types = {str(item).strip().lower() for item in task_types if str(item).strip()}
    requested_type = str(decision_type or "").strip().lower()
    generic_intake = allow_generic_intake and is_generic_intake_decision_type(requested_type)
    if allowed_types and not generic_intake and requested_type not in allowed_types:
        raise AgentPolicyError("当前任务类型不在数字员工岗位范围内")

    channels = scope.get("source_channels") or []
    if isinstance(channels, str):
        channels = [channels]
    allowed_channels = {str(item).strip().lower() for item in channels if str(item).strip()}
    if allowed_channels and str(source_channel or "").strip().lower() not in allowed_channels:
        raise AgentPolicyError("当前业务渠道不在数字员工服务范围内")

    modes = scope.get("allowed_action_modes") or []
    if isinstance(modes, str):
        modes = [modes]
    allowed_modes = {str(item).strip().lower() for item in modes if str(item).strip()}
    if allowed_modes and str(action_mode or "").strip().lower() not in allowed_modes:
        raise AgentPolicyError("当前执行方式超出数字员工岗位权限")

    max_amount = scope.get("max_amount")
    if max_amount is not None and amount is not None:
        try:
            limit = float(max_amount)
        except (TypeError, ValueError):
            limit = 0.0
        if limit > 0 and float(amount) > limit:
            raise AgentPolicyError(f"业务金额 {float(amount):.2f} 超出数字员工岗位权限 {limit:.2f}")


def enforce_agent_budget(db: Session, agent: SavedAgent, user: User) -> None:
    budget = _load_dict(agent.cost_budget_json)
    now = utcnow()
    for period in ("daily", "monthly"):
        cfg = budget.get(period) or {}
        if not isinstance(cfg, dict):
            continue
        since = _period_start(period, now)
        used_tokens, used_cost = _budget_usage(
            db, agent_id=agent.id, user_id=user.id, since=since
        )
        token_limit = int(cfg.get("token_limit") or 0)
        cost_limit = float(cfg.get("cost_limit") or 0.0)
        if token_limit > 0 and used_tokens >= token_limit:
            raise AgentPolicyError(f"数字员工 {period} token 预算已用完")
        if cost_limit > 0 and used_cost >= cost_limit:
            raise AgentPolicyError(f"数字员工 {period} 成本预算已用完")
    max_concurrent = int(budget.get("max_concurrent_runs") or 0)
    if max_concurrent > 0:
        lease_minutes = max(1, int(budget.get("run_lease_minutes") or 60))
        active_since = now - timedelta(minutes=lease_minutes)
        running = (
            db.query(func.count(AgentRun.id))
            .filter(
                AgentRun.agent_id == agent.id,
                AgentRun.user_id == user.id,
                AgentRun.status == "running",
                AgentRun.started_at >= active_since,
            )
            .scalar()
            or 0
        )
        if int(running) >= max_concurrent:
            raise AgentPolicyError("数字员工并发运行数已达到上限")


def resolve_agent_sla(
    agent: Optional[SavedAgent],
    *,
    risk_level: str,
    requested_due_at: Optional[datetime] = None,
) -> tuple[datetime, Dict[str, Any]]:
    """Resolve and snapshot an employee-specific SLA deadline."""
    now = utcnow()
    risk = (risk_level or "medium").strip().lower()
    if requested_due_at is not None:
        return requested_due_at, {
            "source": "request",
            "risk_level": risk,
            "due_at": requested_due_at.isoformat(),
            "captured_at": now.isoformat(),
        }

    default_hours = {"low": 72.0, "medium": 24.0, "high": 8.0, "critical": 2.0}
    cfg = _load_dict(agent.sla_json) if agent is not None else {}
    hours: Any = None
    by_risk = cfg.get("hours_by_risk") or cfg.get("due_hours_by_risk") or {}
    if isinstance(by_risk, dict):
        hours = by_risk.get(risk)
    if hours is None:
        hours = cfg.get("hours", cfg.get("due_hours"))
    if hours is None:
        hours = default_hours.get(risk, 24.0)
    try:
        hours_value = float(hours)
    except (TypeError, ValueError):
        hours_value = default_hours.get(risk, 24.0)
    if hours_value <= 0:
        hours_value = default_hours.get(risk, 24.0)
    due_at = now + timedelta(hours=hours_value)
    return due_at, {
        "source": "agent" if agent is not None and bool(cfg) else "risk_default",
        "agent_id": agent.id if agent is not None else None,
        "risk_level": risk,
        "hours": hours_value,
        "due_at": due_at.isoformat(),
        "captured_at": now.isoformat(),
        "config": cfg,
    }


def agent_escalation_chain(agent: Optional[SavedAgent]) -> List[Dict[str, Any]]:
    """Normalize and snapshot the employee's escalation targets."""
    if agent is None:
        return []
    chain: List[Dict[str, Any]] = []
    for index, raw in enumerate(_load_list(agent.escalation_json)[:20]):
        if not isinstance(raw, dict):
            continue
        try:
            level = int(raw.get("level") or index + 1)
        except (TypeError, ValueError):
            level = index + 1
        assigned_to = str(raw.get("assigned_to") or raw.get("user_id") or "").strip()
        department = str(raw.get("department") or "").strip()
        if not assigned_to and not department:
            continue
        chain.append(
            {
                "level": max(1, level),
                "assigned_to": assigned_to or None,
                "department": department or None,
                "required_role": str(raw.get("required_role") or "editor").strip().lower(),
                "label": str(raw.get("label") or f"第 {max(1, level)} 级升级")[:100],
            }
        )
    chain.sort(key=lambda item: (int(item["level"]), str(item.get("department") or "")))
    return chain


def estimate_run_cost(agent: Optional[SavedAgent], input_text: str, output_text: str) -> tuple[int, int, float]:
    input_tokens = estimate_tokens(input_text)
    output_tokens = estimate_tokens(output_text)
    budget = _load_dict(agent.cost_budget_json) if agent else {}
    input_rate = float(budget.get("input_cost_per_1k") or 0.0)
    output_rate = float(budget.get("output_cost_per_1k") or 0.0)
    cost = round(input_tokens / 1000 * input_rate + output_tokens / 1000 * output_rate, 6)
    return input_tokens, output_tokens, cost


def _compact_json_value(value: Any, *, max_string_chars: int = 4000) -> Any:
    if isinstance(value, str):
        return value[:max_string_chars] + ("...[truncated]" if len(value) > max_string_chars else "")
    if isinstance(value, list):
        return [_compact_json_value(item, max_string_chars=max_string_chars) for item in value[:200]]
    if isinstance(value, dict):
        return {
            str(key): _compact_json_value(item, max_string_chars=max_string_chars)
            for key, item in list(value.items())[:200]
        }
    return value


def _serialize_bounded_list(items: List[Any], *, max_chars: int) -> str:
    compact = _compact_json_value(items)
    raw = json.dumps(compact, ensure_ascii=False, default=str)
    while len(raw) > max_chars and isinstance(compact, list) and compact:
        compact = compact[: max(1, len(compact) // 2)]
        raw = json.dumps(compact, ensure_ascii=False, default=str)
    if len(raw) > max_chars:
        return json.dumps(
            [{"truncated": True, "preview": raw[: max(0, max_chars - 80)]}],
            ensure_ascii=False,
        )
    return raw


def start_agent_run(
    db: Session,
    *,
    user: User,
    agent: Optional[SavedAgent],
    kb_id: Optional[str],
    input_text: str,
    trigger_type: str = "chat",
    trigger_ref: Optional[str] = None,
    session_id: Optional[str] = None,
    case_id: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> AgentRun:
    enforce_digital_employee_policy(agent, user)
    if agent is not None:
        enforce_agent_budget(db, agent, user)
    run = AgentRun(
        agent_id=agent.id if agent else None,
        user_id=user.id,
        case_id=case_id,
        kb_id=kb_id,
        session_id=session_id,
        trigger_type=(trigger_type or "chat")[:40],
        trigger_ref=(trigger_ref or "")[:128] or None,
        input_text=str(input_text or ""),
        metadata_json=json.dumps(metadata or {}, ensure_ascii=False),
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    return run


def finish_agent_run(
    db: Session,
    *,
    run: AgentRun,
    events: List[Dict[str, Any]],
    answer: str = "",
    status: str = "succeeded",
    error_code: Optional[str] = None,
    error_summary: Optional[str] = None,
    model_name: Optional[str] = None,
    human_takeover: bool = False,
    evidence: Optional[List[Dict[str, Any]]] = None,
    ledger_kind: str = "agent_run",
    case_id: Optional[str] = None,
) -> AgentRun:
    attached = db.query(AgentRun).filter(AgentRun.id == run.id).first()
    if attached is None:
        raise ValueError("Agent 运行记录不存在")
    run = attached
    agent = db.query(SavedAgent).filter(SavedAgent.id == run.agent_id).first() if run.agent_id else None
    tool_calls = []
    llm_latencies: List[float] = []
    llm_steps: List[Dict[str, Any]] = []
    tool_latencies: List[float] = []
    for index, event in enumerate(events or []):
        etype = event.get("event")
        data = event.get("data")
        if etype == "llm" and isinstance(data, dict) and data.get("latency_ms") is not None:
            llm_latencies.append(float(data.get("latency_ms") or 0.0))
            llm_steps.append(
                {
                    "step": data.get("step"),
                    "mode": data.get("mode"),
                    "latency_ms": round(float(data.get("latency_ms") or 0.0), 2),
                    "input_chars": int(data.get("input_chars") or 0),
                    "output_chars": int(data.get("output_chars") or 0),
                    "tool_call_count": int(data.get("tool_call_count") or 0),
                }
            )
        if etype in {"action", "observation"}:
            tool_calls.append(
                {
                    "index": index,
                    "event": etype,
                    "data": _compact_json_value(data),
                }
            )
            if isinstance(data, dict) and data.get("latency_ms") is not None:
                tool_latencies.append(float(data.get("latency_ms") or 0.0))
    input_tokens, output_tokens, cost = estimate_run_cost(agent, run.input_text, answer)
    budget = _load_dict(agent.cost_budget_json) if agent else {}
    max_cost = float(budget.get("max_cost_per_run") or 0.0)
    if max_cost > 0 and cost > max_cost:
        status = "blocked"
        error_code = error_code or "run_budget_exceeded"
        error_summary = error_summary or f"单次成本 {cost:.4f} 超过预算 {max_cost:.4f}"
    usage = {"input_tokens": input_tokens, "output_tokens": output_tokens, "total_tokens": input_tokens + output_tokens}
    finished_at = utcnow()
    total_ms = round((finished_at - run.started_at).total_seconds() * 1000.0, 2)
    timings = {
        "total_ms": total_ms,
        "llm_calls_ms": llm_latencies,
        "llm_steps": llm_steps,
        "llm_total_ms": round(sum(llm_latencies), 2),
        "tool_calls_ms": tool_latencies,
        "tool_total_ms": round(sum(tool_latencies), 2),
        "accounted_ms": round(sum(llm_latencies) + sum(tool_latencies), 2),
    }
    run.status = status
    run.output_text = (answer or "")[:32000]
    run.evidence_json = _serialize_bounded_list(evidence or [], max_chars=32000)
    run.tool_calls_json = _serialize_bounded_list(tool_calls, max_chars=64000)
    run.timings_json = json.dumps(timings, ensure_ascii=False)
    run.token_usage_json = json.dumps(usage, ensure_ascii=False)
    run.model_name = (model_name or "")[:160] or None
    run.cost_amount = cost
    if case_id:
        run.case_id = case_id
    run.error_code = error_code
    run.error_summary = error_summary
    run.human_takeover = human_takeover
    run.finished_at = finished_at
    db.add(
        CostLedger(
            run_id=run.id,
            case_id=run.case_id,
            agent_id=run.agent_id,
            user_id=run.user_id,
            department=(agent.department if agent else None),
            kind=(ledger_kind or "agent_run")[:40],
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=input_tokens + output_tokens,
            cost_amount=cost,
            details_json=json.dumps(
                {
                    "model": run.model_name,
                    "status": status,
                    "trigger_type": run.trigger_type,
                    "case_id": run.case_id,
                },
                ensure_ascii=False,
            ),
        )
    )
    db.commit()
    db.refresh(run)
    return run


def agent_run_to_dict(run: AgentRun) -> Dict[str, Any]:
    def load(raw: str | None, default: Any) -> Any:
        try:
            return json.loads(raw or "")
        except (TypeError, ValueError):
            return default

    started = run.started_at
    finished = run.finished_at
    latency_ms = (
        round((finished - started).total_seconds() * 1000)
        if started and finished
        else None
    )
    return {
        "id": run.id,
        "agent_id": run.agent_id,
        "user_id": run.user_id,
        "case_id": run.case_id,
        "kb_id": run.kb_id,
        "session_id": run.session_id,
        "trigger_type": run.trigger_type,
        "trigger_ref": run.trigger_ref,
        "status": run.status,
        "input": run.input_text,
        "output": run.output_text or "",
        "evidence": load(run.evidence_json, []),
        "tool_calls": load(run.tool_calls_json, []),
        "timings": load(run.timings_json, {}),
        "token_usage": load(run.token_usage_json, {}),
        "model_name": run.model_name,
        "cost_amount": run.cost_amount,
        "currency": run.currency,
        "error_code": run.error_code,
        "error_summary": run.error_summary,
        "human_takeover": bool(run.human_takeover),
        "metadata": load(run.metadata_json, {}),
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "latency_ms": latency_ms,
    }


def agent_run_metrics(
    db: Session,
    *,
    agent_id: Optional[str] = None,
    user_id: Optional[str] = None,
    days: int = 30,
) -> Dict[str, Any]:
    since = utcnow() - timedelta(days=max(1, min(days, 365)))
    query = db.query(AgentRun).filter(AgentRun.started_at >= since)
    if agent_id:
        query = query.filter(AgentRun.agent_id == agent_id)
    if user_id:
        query = query.filter(AgentRun.user_id == user_id)
    rows = query.all()
    finished = [row for row in rows if row.finished_at and row.started_at]
    latencies = sorted(
        (row.finished_at - row.started_at).total_seconds() * 1000 for row in finished
    )
    p50 = latencies[min(len(latencies) - 1, math.ceil(len(latencies) * 0.5) - 1)] if latencies else None
    p95 = latencies[min(len(latencies) - 1, math.ceil(len(latencies) * 0.95) - 1)] if latencies else None
    llm_totals = []
    tool_totals = []
    for row in rows:
        timings = _load_dict(row.timings_json)
        if timings.get("llm_total_ms") is not None:
            llm_totals.append(float(timings.get("llm_total_ms") or 0.0))
        if timings.get("tool_total_ms") is not None:
            tool_totals.append(float(timings.get("tool_total_ms") or 0.0))
    return {
        "window_days": days,
        "runs": len(rows),
        "succeeded": sum(1 for row in rows if row.status == "succeeded"),
        "failed": sum(1 for row in rows if row.status in {"failed", "blocked"}),
        "running": sum(1 for row in rows if row.status == "running"),
        "human_takeovers": sum(1 for row in rows if row.human_takeover),
        "success_rate": round(sum(1 for row in rows if row.status == "succeeded") / len(rows), 4) if rows else None,
        "avg_latency_ms": round(sum(latencies) / len(latencies), 2) if latencies else None,
        "p50_latency_ms": round(p50, 2) if p50 is not None else None,
        "p95_latency_ms": round(p95, 2) if p95 is not None else None,
        "avg_llm_ms": round(sum(llm_totals) / len(llm_totals), 2) if llm_totals else None,
        "avg_tool_ms": round(sum(tool_totals) / len(tool_totals), 2) if tool_totals else None,
        "total_tokens": sum(int(_load_dict(row.token_usage_json).get("total_tokens", 0)) for row in rows),
        "total_cost": round(sum(float(row.cost_amount or 0.0) for row in rows), 6),
    }


def link_agent_runs_to_case(
    db: Session,
    *,
    run_ids: List[str],
    case_id: str,
    commit: bool = True,
) -> int:
    """Attach collaboration runs and their cost entries to the final case."""
    ids = [str(item) for item in run_ids if str(item).strip()]
    if not ids or not case_id:
        return 0
    updated = (
        db.query(AgentRun)
        .filter(AgentRun.id.in_(ids), AgentRun.case_id.is_(None))
        .update({AgentRun.case_id: case_id}, synchronize_session=False)
    )
    (
        db.query(CostLedger)
        .filter(CostLedger.run_id.in_(ids), CostLedger.case_id.is_(None))
        .update({CostLedger.case_id: case_id}, synchronize_session=False)
    )
    if commit:
        db.commit()
    return int(updated)


def run_usage_summary(db: Session, run_ids: List[str]) -> Dict[str, Any]:
    """Aggregate usage for a multi-employee decision before case creation."""
    ids = [str(item) for item in run_ids if str(item).strip()]
    if not ids:
        return {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cost_amount": 0.0}
    rows = db.query(AgentRun).filter(AgentRun.id.in_(ids)).all()
    input_tokens = output_tokens = total_tokens = 0
    for row in rows:
        usage = _load_dict(row.token_usage_json)
        input_tokens += int(usage.get("input_tokens", 0) or 0)
        output_tokens += int(usage.get("output_tokens", 0) or 0)
        total_tokens += int(usage.get("total_tokens", 0) or 0)
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
        "cost_amount": round(sum(float(row.cost_amount or 0.0) for row in rows), 6),
    }


def fail_running_runs_for_trigger(
    db: Session,
    *,
    trigger_type: str,
    trigger_ref: str,
    error_code: str,
    error_summary: str,
) -> int:
    """Close runs left open by a downstream transaction or orchestration error."""
    if not trigger_ref:
        return 0
    rows = (
        db.query(AgentRun)
        .filter(
            AgentRun.trigger_type == trigger_type,
            AgentRun.trigger_ref == trigger_ref,
            AgentRun.status == "running",
        )
        .all()
    )
    for row in rows:
        finish_agent_run(
            db,
            run=row,
            events=[],
            status="failed",
            error_code=error_code,
            error_summary=error_summary,
        )
    return len(rows)


__all__ = [
    "AgentPolicyError",
    "agent_run_metrics",
    "agent_run_to_dict",
    "agent_escalation_chain",
    "enforce_agent_budget",
    "enforce_digital_employee_policy",
    "enforce_agent_request_policy",
    "estimate_run_cost",
    "estimate_tokens",
    "fail_running_runs_for_trigger",
    "finish_agent_run",
    "link_agent_runs_to_case",
    "resolve_agent_sla",
    "run_usage_summary",
    "start_agent_run",
]
