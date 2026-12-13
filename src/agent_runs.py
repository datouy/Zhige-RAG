"""Digital-employee run ledger, budget enforcement and operating metrics."""
from __future__ import annotations

import json
import math
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from src.db.models import AgentRun, CostLedger, SavedAgent, User
from src.utils import utcnow


class AgentPolicyError(RuntimeError):
    """Digital-employee policy prevents a run."""


def _load_dict(raw: Optional[str]) -> Dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def estimate_tokens(text: str) -> int:
    try:
        import tiktoken

        return len(tiktoken.get_encoding("cl100k_base").encode(text or ""))
    except Exception:
        value = str(text or "")
        chinese = sum(1 for char in value if "\u4e00" <= char <= "\u9fff")
        return chinese + max(0, (len(value) - chinese + 3) // 4)


def _period_start(period: str, now: datetime) -> datetime:
    if period == "daily":
        return datetime(now.year, now.month, now.day)
    if period == "weekly":
        start = now - timedelta(days=now.weekday())
        return datetime(start.year, start.month, start.day)
    return datetime(now.year, now.month, 1)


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
        now = datetime.now()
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
    metadata: Optional[Dict[str, Any]] = None,
) -> AgentRun:
    enforce_digital_employee_policy(agent, user)
    if agent is not None:
        enforce_agent_budget(db, agent, user)
    run = AgentRun(
        agent_id=agent.id if agent else None,
        user_id=user.id,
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
) -> AgentRun:
    attached = db.query(AgentRun).filter(AgentRun.id == run.id).first()
    if attached is None:
        raise ValueError("Agent 运行记录不存在")
    run = attached
    agent = db.query(SavedAgent).filter(SavedAgent.id == run.agent_id).first() if run.agent_id else None
    tool_calls = []
    timings = {}
    for index, event in enumerate(events or []):
        etype = event.get("event")
        data = event.get("data")
        if etype in {"action", "observation"}:
            tool_calls.append({"index": index, "event": etype, "data": data})
            if isinstance(data, dict) and data.get("latency_ms") is not None:
                timings[f"tool_{len(tool_calls)}_ms"] = data.get("latency_ms")
    input_tokens = estimate_tokens(run.input_text)
    output_tokens = estimate_tokens(answer)
    budget = _load_dict(agent.cost_budget_json) if agent else {}
    input_rate = float(budget.get("input_cost_per_1k") or 0.0)
    output_rate = float(budget.get("output_cost_per_1k") or 0.0)
    cost = round(input_tokens / 1000 * input_rate + output_tokens / 1000 * output_rate, 6)
    max_cost = float(budget.get("max_cost_per_run") or 0.0)
    if max_cost > 0 and cost > max_cost:
        status = "blocked"
        error_code = error_code or "run_budget_exceeded"
        error_summary = error_summary or f"单次成本 {cost:.4f} 超过预算 {max_cost:.4f}"
    usage = {"input_tokens": input_tokens, "output_tokens": output_tokens, "total_tokens": input_tokens + output_tokens}
    run.status = status
    run.output_text = (answer or "")[:32000]
    run.evidence_json = json.dumps(evidence or [], ensure_ascii=False)[:32000]
    run.tool_calls_json = json.dumps(tool_calls, ensure_ascii=False, default=str)[:64000]
    run.timings_json = json.dumps(timings, ensure_ascii=False)
    run.token_usage_json = json.dumps(usage, ensure_ascii=False)
    run.model_name = (model_name or "")[:160] or None
    run.cost_amount = cost
    run.error_code = error_code
    run.error_summary = error_summary
    run.human_takeover = human_takeover
    run.finished_at = utcnow()
    db.add(
        CostLedger(
            run_id=run.id,
            agent_id=run.agent_id,
            user_id=run.user_id,
            department=(agent.department if agent else None),
            kind="agent_run",
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=input_tokens + output_tokens,
            cost_amount=cost,
            details_json=json.dumps({"model": run.model_name, "status": status}, ensure_ascii=False),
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
    p95 = latencies[min(len(latencies) - 1, math.ceil(len(latencies) * 0.95) - 1)] if latencies else None
    return {
        "window_days": days,
        "runs": len(rows),
        "succeeded": sum(1 for row in rows if row.status == "succeeded"),
        "failed": sum(1 for row in rows if row.status in {"failed", "blocked"}),
        "running": sum(1 for row in rows if row.status == "running"),
        "human_takeovers": sum(1 for row in rows if row.human_takeover),
        "success_rate": round(sum(1 for row in rows if row.status == "succeeded") / len(rows), 4) if rows else None,
        "avg_latency_ms": round(sum(latencies) / len(latencies), 2) if latencies else None,
        "p95_latency_ms": round(p95, 2) if p95 is not None else None,
        "total_tokens": sum(int(_load_dict(row.token_usage_json).get("total_tokens", 0)) for row in rows),
        "total_cost": round(sum(float(row.cost_amount or 0.0) for row in rows), 6),
    }


__all__ = [
    "AgentPolicyError",
    "agent_run_metrics",
    "agent_run_to_dict",
    "enforce_agent_budget",
    "enforce_digital_employee_policy",
    "estimate_tokens",
    "finish_agent_run",
    "start_agent_run",
]
