"""Provision one declarative digital-employee role and its MCP tools.

The role file is the source of truth for the employee prompt, scope, SLA,
budgets, escalation and allow-listed tools. Re-running the command updates the
same employee instead of creating duplicates.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.agent_profiles import normalize_tool_names
from src.db.database import SessionLocal, init_db
from src.db.models import KnowledgeBase, MCPServer, SavedAgent, User
from src.kb_service import create_kb, ensure_default_kb
from src.mcp_stdio import discover_mcp_tools, mcp_tool_name, resolve_mcp_launch
from src.utils import get_logger, utcnow


logger = get_logger("digital_employee.provision")


def _load_role(path: Path) -> Dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("岗位配置必须是 JSON 对象")
    required = {"name", "role_code", "instructions", "scope", "sla", "cost_budget"}
    missing = sorted(required - set(value))
    if missing:
        raise ValueError(f"岗位配置缺少字段: {', '.join(missing)}")
    return value


def _resolve_placeholders(value: Any, variables: Dict[str, str]) -> Any:
    if isinstance(value, str):
        resolved = value
        for key, replacement in variables.items():
            resolved = resolved.replace(f"${{{key}}}", replacement)
        return resolved
    if isinstance(value, list):
        return [_resolve_placeholders(item, variables) for item in value]
    if isinstance(value, dict):
        return {
            key: _resolve_placeholders(item, variables)
            for key, item in value.items()
        }
    return value


def _select_user(db, *, username: str | None, user_id: str | None) -> User:
    query = db.query(User).filter(User.is_active.is_(True))
    if user_id:
        user = query.filter(User.id == user_id).first()
    elif username:
        user = query.filter(User.username == username).first()
    else:
        user = query.filter(User.is_admin.is_(True)).order_by(User.created_at.asc()).first()
        if user is None:
            user = query.order_by(User.created_at.asc()).first()
    if user is None:
        raise ValueError("找不到可用于绑定数字员工的活动用户")
    return user


def _ensure_kb(db, user: User, name: str | None, *, dry_run: bool = False):
    wanted = (name or "").strip()
    existing = (
        db.query(KnowledgeBase)
        .filter(KnowledgeBase.user_id == user.id, KnowledgeBase.name == wanted)
        .first()
        if wanted
        else None
    )
    if existing is not None:
        return existing
    default_kb = (
        db.query(KnowledgeBase)
        .filter(KnowledgeBase.user_id == user.id, KnowledgeBase.is_default.is_(True))
        .first()
    )
    if dry_run:
        # A named role KB is a planned resource during dry-run.  Returning the
        # default KB would make three independently scoped employees look as if
        # they share one knowledge base, hiding the isolation risk in the plan.
        planned_name = wanted or (default_kb.name if default_kb else "dry-run-default")
        return SimpleNamespace(
            id=f"dry-run-kb:{planned_name}",
            name=planned_name,
            collection_name=f"dry-run:{planned_name}",
        )
    if not wanted:
        from api.deps import get_runtime_config

        return ensure_default_kb(db, user.id, get_runtime_config())
    from api.deps import get_runtime_config

    return create_kb(
        db,
        user,
        wanted,
        "算法工程师数字员工使用的制度、代码规范、实验记录和技术文档",
        get_runtime_config(),
    )


def _provision_mcp(
    db,
    *,
    user: User,
    specs: List[Dict[str, Any]],
    variables: Dict[str, str],
    timeout: float,
) -> tuple[List[str], List[Dict[str, Any]]]:
    tool_names: List[str] = []
    reports: List[Dict[str, Any]] = []
    admin = bool(user.is_admin or user.role == "admin")
    for raw in specs:
        spec = _resolve_placeholders(raw, variables)
        name = str(spec.get("name") or "").strip()
        command = str(spec.get("command") or "").strip()
        args = [str(item) for item in (spec.get("args") or [])]
        if not name or not command:
            raise ValueError("MCP 配置缺少 name 或 command")
        resolve_mcp_launch(command, args)
        remote_tools = discover_mcp_tools(command, args, timeout=timeout)
        available = {str(item.get("name") or "") for item in remote_tools}
        requested = [str(item) for item in (spec.get("remote_tools") or [])]
        missing = sorted(set(requested) - available)
        if missing:
            logger.warning("MCP %s 未发现工具: %s", name, ", ".join(missing))

        server = (
            db.query(MCPServer)
            .filter(MCPServer.user_id == user.id, MCPServer.name == name)
            .first()
        )
        if server is None:
            server = MCPServer(user_id=user.id, name=name)
            db.add(server)
        server.command = command
        server.args_json = json.dumps(args, ensure_ascii=False)
        server.enabled = True
        server.approval_status = "approved" if admin else "pending"
        server.approved_by = user.id if admin else None
        server.approved_at = utcnow() if admin else None
        server.tool_count = len(available)
        server.last_error = None
        server.last_checked_at = utcnow()
        db.flush()

        mapping = {
            remote: mcp_tool_name(server.id, remote)
            for remote in requested
            if remote in available and admin
        }
        tool_names.extend(mapping.values())
        reports.append(
            {
                "name": name,
                "server_id": server.id,
                "approval_status": server.approval_status,
                "available_tools": sorted(available),
                "enabled_tools": sorted(mapping.keys()),
                "last_checked_at": server.last_checked_at.isoformat(),
            }
        )
    return tool_names, reports


def provision(
    *,
    role_path: Path,
    username: str | None = None,
    user_id: str | None = None,
    repository_root: Path,
    mcp_timeout: float = 120.0,
    skip_mcp: bool = False,
    dry_run: bool = False,
) -> Dict[str, Any]:
    role = _load_role(role_path)
    init_db()
    db = SessionLocal()
    try:
        user = _select_user(db, username=username, user_id=user_id)
        kb = _ensure_kb(
            db,
            user,
            str(role.get("kb_name") or ""),
            dry_run=dry_run,
        )
        variables = {
            "REPOSITORY_ROOT": str(repository_root.resolve()),
            "WORKSPACE_ROOT": str(ROOT.resolve()),
            "USER_ID": user.id,
            "USERNAME": user.username,
            "DEPARTMENT": str(role.get("department") or user.department or ""),
        }
        mcp_tools, mcp_reports = ([], []) if skip_mcp else _provision_mcp(
            db,
            user=user,
            specs=list(role.get("mcp_servers") or []),
            variables=variables,
            timeout=mcp_timeout,
        )
        allowed_tools = normalize_tool_names(
            list(role.get("builtin_tools") or []) + mcp_tools
        )
        name = str(role["name"]).strip()
        agent = (
            db.query(SavedAgent)
            .filter(SavedAgent.user_id == user.id, SavedAgent.name == name)
            .first()
        )
        if agent is None:
            agent = SavedAgent(user_id=user.id, kb_id=kb.id, name=name)
            db.add(agent)
        scope_payload = dict(role.get("scope") or {})
        scope_payload["routing"] = role.get("routing") or {}
        scope_payload["acceptance_checks"] = role.get("acceptance_checks") or {}
        scope_payload["response_policy"] = role.get("response_policy") or {}
        response_policy = role.get("response_policy") or {}
        response_suffix = ""
        if response_policy:
            response_suffix = (
                f"\n\n应答策略：简单事实或状态查询最多 "
                f"{int(response_policy.get('simple_answer_max_chars') or 600)} 个中文字符，"
                "不套用完整长模板；复杂方案最多 "
                f"{int(response_policy.get('complex_answer_max_chars') or 1800)} 个中文字符。"
                "可并行且互不依赖的工具必须在同一轮调用。"
                "最终回答不得出现 Thought、Action、Observation 或英文过程草稿。"
            )
        agent.kb_id = kb.id
        agent.instructions = (str(role["instructions"]).strip() + response_suffix)[:4000]
        agent.allowed_tools_json = json.dumps(allowed_tools, ensure_ascii=False)
        agent.max_steps = max(1, min(int(role.get("max_steps") or 10), 20))
        agent.role_code = str(role.get("role_code") or "").strip() or None
        agent.department = str(role.get("department") or user.department or "").strip() or None
        agent.scope_json = json.dumps(scope_payload, ensure_ascii=False)
        agent.sla_json = json.dumps(role.get("sla") or {}, ensure_ascii=False)
        agent.cost_budget_json = json.dumps(role.get("cost_budget") or {}, ensure_ascii=False)
        agent.shift_json = json.dumps(role.get("shift") or {}, ensure_ascii=False)
        agent.escalation_json = json.dumps(role.get("escalation") or [], ensure_ascii=False)
        agent.status = str(role.get("status") or "active")
        db.flush()
        report = {
            "status": "dry_run" if dry_run else "provisioned",
            "user": {"id": user.id, "username": user.username, "department": user.department},
            "knowledge_base": {"id": kb.id, "name": kb.name},
            "agent": {
                "id": agent.id,
                "name": agent.name,
                "role_code": agent.role_code,
                "department": agent.department,
                "allowed_tools": allowed_tools,
                "max_steps": agent.max_steps,
                "status": agent.status,
            },
            "mcp_servers": mcp_reports,
            "acceptance_checks": role.get("acceptance_checks") or {},
        }
        if dry_run:
            db.rollback()
        else:
            db.commit()
        return report
    finally:
        db.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="从岗位 JSON 幂等部署数字员工与 MCP")
    parser.add_argument(
        "role_config",
        nargs="?",
        default=str(ROOT / "config" / "digital_employees" / "algorithm_engineer.json"),
    )
    parser.add_argument("--username")
    parser.add_argument("--user-id")
    parser.add_argument("--repository-root", default=str(ROOT))
    parser.add_argument("--mcp-timeout", type=float, default=120.0)
    parser.add_argument("--skip-mcp", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    report = provision(
        role_path=Path(args.role_config).resolve(),
        username=args.username,
        user_id=args.user_id,
        repository_root=Path(args.repository_root).resolve(),
        mcp_timeout=args.mcp_timeout,
        skip_mcp=args.skip_mcp,
        dry_run=args.dry_run,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
