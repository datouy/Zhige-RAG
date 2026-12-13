"""保存 Agent 的规范化与所有权校验。"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from src.db.models import SavedAgent, User
from src.kb_service import get_accessible_kb


class SavedAgentError(ValueError):
    """Agent 不存在、无权限或配置无效。"""


def normalize_tool_names(values: Optional[List[str]]) -> List[str]:
    names: List[str] = []
    seen: set[str] = set()
    for value in values or []:
        name = str(value or "").strip()
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", name) or name in seen:
            continue
        seen.add(name)
        names.append(name)
        if len(names) >= 40:
            break
    return names


def agent_allowed_tools(agent: SavedAgent) -> List[str]:
    try:
        values = json.loads(agent.allowed_tools_json or "[]")
    except (TypeError, ValueError):
        return []
    return normalize_tool_names(values if isinstance(values, list) else [])


def saved_agent_dict(agent: SavedAgent) -> Dict[str, Any]:
    def load(raw: Optional[str], default: Any) -> Any:
        try:
            return json.loads(raw or "")
        except (TypeError, ValueError):
            return default

    return {
        "id": agent.id,
        "name": agent.name,
        "kb_id": agent.kb_id,
        "instructions": agent.instructions or "",
        "allowed_tools": agent_allowed_tools(agent),
        "max_steps": int(agent.max_steps or 5),
        "role_code": agent.role_code,
        "department": agent.department or "",
        "scope": load(agent.scope_json, {}),
        "sla": load(agent.sla_json, {}),
        "cost_budget": load(agent.cost_budget_json, {}),
        "shift": load(agent.shift_json, {}),
        "escalation": load(agent.escalation_json, []),
        "status": agent.status or "active",
        "created_at": agent.created_at.isoformat() if agent.created_at else None,
        "updated_at": agent.updated_at.isoformat() if agent.updated_at else None,
    }


def get_saved_agent(db: Session, user_id: str, agent_id: str) -> SavedAgent:
    agent = (
        db.query(SavedAgent)
        .filter(SavedAgent.id == agent_id, SavedAgent.user_id == user_id)
        .first()
    )
    if agent is None:
        raise SavedAgentError("Agent 不存在或无权访问")
    return agent


def saved_agent_runtime(db: Session, user_id: str, agent_id: str) -> Dict[str, Any]:
    """返回经过所有权校验、可安全跨线程传递的 Agent 配置。"""
    agent = get_saved_agent(db, user_id, agent_id)
    user = db.query(User).filter(User.id == user_id, User.is_active.is_(True)).first()
    if user is None:
        raise SavedAgentError("用户不存在或已停用")
    kb, access_role = get_accessible_kb(db, user, agent.kb_id)
    return {
        "id": agent.id,
        "name": agent.name,
        "kb": {
            "id": kb.id,
            "collection_name": kb.collection_name,
            "owner_id": kb.user_id,
            "access_role": access_role,
        },
        "instructions": agent.instructions or "",
        "allowed_tools": agent_allowed_tools(agent),
        "max_steps": int(agent.max_steps or 5),
        "role_code": agent.role_code,
        "department": agent.department or user.department,
        "scope": _json_load(agent.scope_json, {}),
        "sla": _json_load(agent.sla_json, {}),
        "cost_budget": _json_load(agent.cost_budget_json, {}),
        "shift": _json_load(agent.shift_json, {}),
        "escalation": _json_load(agent.escalation_json, []),
        "status": agent.status or "active",
        "updated_at": agent.updated_at.isoformat() if agent.updated_at else "",
    }


def _json_load(raw: Optional[str], default: Any) -> Any:
    try:
        return json.loads(raw or "")
    except (TypeError, ValueError):
        return default


__all__ = [
    "SavedAgentError",
    "agent_allowed_tools",
    "get_saved_agent",
    "normalize_tool_names",
    "saved_agent_dict",
    "saved_agent_runtime",
]
