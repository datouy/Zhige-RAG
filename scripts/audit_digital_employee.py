"""Audit whether a digital employee meets the production deployment baseline."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.agent_profiles import agent_allowed_tools
from src.agent_runs import agent_run_metrics
from src.db.database import SessionLocal, init_db
from src.db.models import KnowledgeBase, MCPServer, SavedAgent


def _load(raw: str | None, default: Any) -> Any:
    try:
        return json.loads(raw or "")
    except (TypeError, ValueError):
        return default


def audit_employee(db, agent: SavedAgent, *, days: int = 30) -> Dict[str, Any]:
    checks: List[Dict[str, Any]] = []

    def check(name: str, passed: bool, detail: str, *, warning_only: bool = False) -> None:
        checks.append(
            {
                "name": name,
                "status": "pass" if passed else ("warn" if warning_only else "fail"),
                "detail": detail,
            }
        )

    check("role_code", bool((agent.role_code or "").strip()), agent.role_code or "missing")
    check("department", bool((agent.department or "").strip()), agent.department or "missing")
    check(
        "job_instructions",
        len((agent.instructions or "").strip()) >= 100,
        f"{len((agent.instructions or '').strip())} characters",
    )
    kb = db.query(KnowledgeBase).filter(KnowledgeBase.id == agent.kb_id).first()
    check("knowledge_base", kb is not None, agent.kb_id or "missing")

    scope = _load(agent.scope_json, {})
    task_types = scope.get("decision_types") or scope.get("task_types") or []
    check("task_scope", bool(task_types), f"{len(task_types)} task types")
    acceptance = scope.get("acceptance_checks") or {}
    check(
        "acceptance_contract",
        bool(acceptance.get("must_include") or acceptance.get("forbidden_actions")),
        "must_include/forbidden_actions configured",
    )
    response_policy = scope.get("response_policy") or {}
    check(
        "response_budget",
        int(response_policy.get("simple_answer_max_chars") or 0) > 0
        and int(response_policy.get("complex_answer_max_chars") or 0) > 0,
        "simple/complex response budgets configured",
    )
    routing = scope.get("routing") or {}
    routing_ready = all(
        routing.get(key)
        for key in (
            "capability_description",
            "positive_examples",
            "negative_examples",
            "required_inputs",
            "cross_department_triggers",
        )
    )
    check(
        "routing_contract",
        bool(routing_ready),
        "capability examples, required inputs and cross-department triggers configured",
        warning_only=True,
    )

    sla = _load(agent.sla_json, {})
    valid_sla = bool(
        sla.get("hours_by_risk")
        or sla.get("due_hours_by_risk")
        or float(sla.get("hours") or 0) > 0
    )
    check("employee_sla", valid_sla, "employee SLA configured")

    budget = _load(agent.cost_budget_json, {})
    has_period_budget = any(
        isinstance(budget.get(period), dict)
        and (
            float(budget[period].get("token_limit") or 0) > 0
            or float(budget[period].get("cost_limit") or 0) > 0
        )
        for period in ("daily", "monthly")
    )
    check("period_budget", has_period_budget, "daily or monthly budget configured")
    check(
        "single_run_cost",
        float(budget.get("max_cost_per_run") or 0) > 0,
        "max_cost_per_run configured",
    )
    check(
        "cost_rates",
        float(budget.get("input_cost_per_1k") or 0) > 0
        or float(budget.get("output_cost_per_1k") or 0) > 0,
        "token cost rates configured",
    )
    check(
        "concurrency_limit",
        int(budget.get("max_concurrent_runs") or 0) > 0,
        "max_concurrent_runs configured",
    )

    shift = _load(agent.shift_json, {})
    shift_valid = "enforced" in shift and (
        not shift.get("enforced") or bool(shift.get("windows"))
    )
    check("shift_policy", shift_valid, "shift policy is explicit")
    escalation = _load(agent.escalation_json, [])
    check("escalation_path", bool(escalation), f"{len(escalation)} levels")

    tool_names = agent_allowed_tools(agent)
    check("tool_allowlist", bool(tool_names), f"{len(tool_names)} tools")
    servers = (
        db.query(MCPServer)
        .filter(MCPServer.user_id == agent.user_id, MCPServer.enabled.is_(True))
        .all()
    )
    approved_prefixes = {
        server.id[:8]
        for server in servers
        if server.approval_status == "approved"
    }
    mcp_tools = [name for name in tool_names if name.startswith("mcp_")]
    unresolved = [
        name
        for name in mcp_tools
        if not any(name.startswith(f"mcp_{prefix}_") for prefix in approved_prefixes)
    ]
    check(
        "mcp_authorization",
        not unresolved,
        "all MCP tools belong to approved servers" if not unresolved else ", ".join(unresolved),
    )

    try:
        from api.deps import get_runtime_config

        runtime = get_runtime_config()
        llm = runtime.get("llm") or {}
        backend = str(llm.get("backend") or "").strip().lower()
        llm_ready = backend in {"local", "ollama", "openai"}
        if backend == "openai":
            llm_ready = bool((llm.get("openai") or {}).get("api_key"))
        elif backend == "ollama":
            llm_ready = bool((llm.get("ollama") or {}).get("base_url"))
        elif backend == "local":
            llm_ready = bool(llm.get("model_name") or llm.get("model_path"))
    except Exception:
        backend = "unavailable"
        llm_ready = False
    check(
        "generative_runtime",
        llm_ready,
        f"LLM backend: {backend or 'extractive'}",
    )

    metrics = agent_run_metrics(db, agent_id=agent.id, user_id=agent.user_id, days=days)
    check(
        "observed_runs",
        int(metrics.get("runs") or 0) > 0,
        f"{int(metrics.get('runs') or 0)} runs in {days} days",
        warning_only=True,
    )
    failures = [item for item in checks if item["status"] == "fail"]
    warnings = [item for item in checks if item["status"] == "warn"]
    return {
        "status": "ready" if not failures else "not_ready",
        "agent": {
            "id": agent.id,
            "name": agent.name,
            "role_code": agent.role_code,
            "department": agent.department,
            "status": agent.status,
        },
        "checks": checks,
        "failures": len(failures),
        "warnings": len(warnings),
        "metrics": metrics,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="审计数字员工的生产部署基线")
    selector = parser.add_mutually_exclusive_group(required=True)
    selector.add_argument("--agent-id")
    selector.add_argument("--role-code")
    parser.add_argument("--days", type=int, default=30)
    args = parser.parse_args()
    init_db()
    db = SessionLocal()
    try:
        query = db.query(SavedAgent)
        if args.agent_id:
            query = query.filter(SavedAgent.id == args.agent_id)
        else:
            query = query.filter(SavedAgent.role_code == args.role_code)
        agent = query.order_by(SavedAgent.updated_at.desc()).first()
        if agent is None:
            raise ValueError("找不到数字员工")
        report = audit_employee(db, agent, days=max(1, min(args.days, 365)))
    finally:
        db.close()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "ready" else 1


if __name__ == "__main__":
    raise SystemExit(main())
