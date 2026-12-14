"""Agent 路由：保存配置、REST 调用与 WebSocket 流式调用。"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import re
import threading
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from api.deps import get_llm_gate, get_runtime_config, get_runtime_pipeline
from src.agent_runs import (
    AgentPolicyError,
    agent_run_metrics,
    agent_run_to_dict,
    finish_agent_run,
    start_agent_run,
)
from src.agent_profiles import SavedAgentError, saved_agent_runtime
from src.db.database import get_db
from src.db.models import AgentRun, KnowledgeBase, MCPServer, SavedAgent, User
from src.kb_service import KBError
from src.mcp_stdio import MCPTool, discover_mcp_tools, mcp_tool_name
from src.middleware.identity import get_current_user
from src.utils import get_logger

logger = get_logger("api.routes.agent")
router = APIRouter()


def _visible_groups(user: User) -> List[str]:
    groups = {"*"}
    department = str(getattr(user, "department", "") or "").strip()
    if department:
        groups.add(department)
    return sorted(groups)


# 缓存键始终包含用户、知识库集合与工具权限；保存 Agent 还包含版本。
_agent_tools_cache: Dict[Any, Any] = {}
_agent_cache: Dict[Any, Any] = {}
_agent_lock = threading.RLock()


def _server_args(server: MCPServer) -> List[str]:
    try:
        value = json.loads(server.args_json or "[]")
    except (TypeError, ValueError):
        return []
    return [str(item) for item in value] if isinstance(value, list) else []


def _load_mcp_tools(user_id: str, allowed_tools: List[str]):
    """只发现白名单中实际选中的 MCP 工具；单个服务失败不拖垮 Agent。"""
    from src.agent import ToolRegistry
    from src.db.database import SessionLocal

    registry = ToolRegistry()
    allowed = set(allowed_tools)
    if not any(name.startswith("mcp_") for name in allowed):
        return registry

    with SessionLocal() as db:
        servers = (
            db.query(MCPServer)
            .filter(
                MCPServer.user_id == user_id,
                MCPServer.enabled.is_(True),
                MCPServer.approval_status == "approved",
            )
            .all()
        )
    timeout = float(os.getenv("MCP_TIMEOUT_SECONDS", "20"))
    for server in servers:
        try:
            remote_tools = discover_mcp_tools(
                server.command,
                _server_args(server),
                timeout=timeout,
                pool_key=server.id,
            )
        except Exception as exc:  # noqa: BLE001 - 离线连接器不应让整个 Agent 无法启动
            logger.warning("加载 MCP 服务 %s 失败: %s", server.id, exc)
            continue
        for item in remote_tools:
            remote_name = str(item.get("name") or "")
            local_name = mcp_tool_name(server.id, remote_name)
            if local_name not in allowed:
                continue
            registry.register(
                MCPTool(
                    server_id=server.id,
                    server_name=server.name,
                    remote_name=remote_name,
                    description=str(item.get("description") or ""),
                    parameters=item.get("inputSchema") or {},
                    command=server.command,
                    args=_server_args(server),
                    timeout=timeout,
                )
            )
    return registry


def _get_agent_tools(
    user_id: Optional[str] = None,
    kb: Optional[Dict[str, str]] = None,
    allowed_tools: Optional[List[str]] = None,
    allowed_groups: Optional[List[str]] = None,
):
    """构造与用户、知识库和工具白名单严格绑定的工具集。"""
    kb_key = kb.get("collection_name") if kb else None
    allowed_key = None if allowed_tools is None else tuple(sorted(allowed_tools))
    groups_key = tuple(sorted(allowed_groups or ["*"]))
    cache_key = (user_id or "__global__", kb_key, allowed_key, groups_key)
    if cache_key in _agent_tools_cache:
        return _agent_tools_cache[cache_key]

    with _agent_lock:
        if cache_key in _agent_tools_cache:
            return _agent_tools_cache[cache_key]
        from src.agent import BuiltinTools
        from src.factories import TenantAwareFactory

        cfg = get_runtime_config()
        if kb and kb.get("collection_name"):
            vector_store = TenantAwareFactory.get_chroma_store_by_name(
                kb["collection_name"], cfg
            )
        elif user_id:
            vector_store = TenantAwareFactory.get_chroma_store(user_id, cfg)
        else:
            from api.deps import get_vector_store

            vector_store = get_vector_store()

        builtin_names = None
        if allowed_tools is not None:
            builtin_names = [name for name in allowed_tools if not name.startswith("mcp_")]
        tools = BuiltinTools.create(
            vector_store=vector_store,
            include=builtin_names,
            allowed_groups=list(groups_key),
        )
        if user_id and allowed_tools is not None:
            for tool in _load_mcp_tools(user_id, allowed_tools).list_tools():
                tools.register(tool)
        _agent_tools_cache[cache_key] = tools
        return tools


def _get_agent(
    user_id: Optional[str] = None,
    kb: Optional[Dict[str, str]] = None,
    saved_agent: Optional[Dict[str, Any]] = None,
    allowed_groups: Optional[List[str]] = None,
):
    groups_key = tuple(sorted(allowed_groups or ["*"]))
    """按完整配置缓存 ReActAgent；LLM 仍由全局 Pipeline 共享。"""
    if saved_agent:
        kb = saved_agent.get("kb") or kb
        allowed_tools = list(saved_agent.get("allowed_tools") or [])
        instructions = str(saved_agent.get("instructions") or "")
        prompt_hash = hashlib.sha256(instructions.encode("utf-8")).hexdigest()[:16]
        cache_key = (
            user_id or "__global__",
            (kb or {}).get("collection_name"),
            saved_agent.get("id"),
            saved_agent.get("updated_at"),
            prompt_hash,
            tuple(sorted(allowed_tools)),
            int(saved_agent.get("max_steps") or 5),
            groups_key,
        )
    else:
        allowed_tools = None
        instructions = ""
        cache_key = (
            user_id or "__global__",
            (kb or {}).get("collection_name"),
            None,
            groups_key,
        )

    if cache_key in _agent_cache:
        return _agent_cache[cache_key]
    with _agent_lock:
        if cache_key in _agent_cache:
            return _agent_cache[cache_key]
        from src.agent import ReActAgent

        pipeline = get_runtime_pipeline(user_id=user_id, kb=kb)
        try:
            pipeline.ensure_llm()
        except RuntimeError as exc:
            raise HTTPException(
                status_code=503,
                detail=(
                    "ReAct Agent 依赖生成式 LLM；当前为无 LLM 模式。"
                    "请使用 /api/v1/chat 获取带引用的检索摘录。"
                ),
            ) from exc
        except Exception as exc:  # noqa: BLE001
            logger.warning("ensure_llm 失败：%s", exc)
        llm = getattr(pipeline, "llm", None)
        if llm is None:
            raise RuntimeError("Pipeline 未加载 LLM，无法启动 Agent")

        cfg = get_runtime_config()
        default_steps = int((cfg.get("agent") or {}).get("max_steps", 5))
        max_steps = int((saved_agent or {}).get("max_steps") or default_steps)
        tools = _get_agent_tools(
            user_id,
            kb=kb,
            allowed_tools=allowed_tools,
            allowed_groups=list(groups_key),
        )
        decision_provider = None
        if ((cfg.get("decision", {}) or {}).get("tool_select", {}) or {}).get("enabled"):
            decision_provider = pipeline._get_decision_provider()
        _agent_cache[cache_key] = ReActAgent(
            llm=llm,
            tools=tools,
            max_steps=max_steps,
            decision_provider=decision_provider,
            system_prompt=instructions,
        )
        return _agent_cache[cache_key]


def _with_steps(agent, max_steps: Optional[int]):
    if max_steps is None or max_steps == agent.max_steps:
        return agent
    from src.agent import ReActAgent

    return ReActAgent(
        llm=agent.llm,
        tools=agent.tools,
        max_steps=max_steps,
        decision_provider=getattr(agent, "decision_provider", None),
        system_prompt=getattr(agent, "system_prompt", None),
    )


def _agent_request_controls(
    agent,
    saved_agent: Optional[Dict[str, Any]],
    query: str,
) -> tuple[Optional[Any], str, Optional[int]]:
    """Build per-request generation limits without mutating the cached Agent."""
    scope = (saved_agent or {}).get("scope") or {}
    policy = scope.get("response_policy") or {}
    if not policy:
        return None, "", None
    simple_limit = max(120, int(policy.get("simple_answer_max_chars") or 600))
    complex_limit = max(simple_limit, int(policy.get("complex_answer_max_chars") or 1800))
    explicit_limit = re.search(r"不超过\s*([0-9]{2,4})\s*字", query or "")
    complex_markers = (
        "方案", "设计", "评测", "上线", "迁移", "实现", "审查", "分析",
        "报告", "计划", "风险", "对比", "论文", "架构", "训练", "数据泄漏",
    )
    quick_markers = ("快速", "只输出", "简短", "一句话")
    simple = (
        len(query or "") < 320
        and (any(marker in query for marker in quick_markers) or not any(marker in query for marker in complex_markers))
    )
    char_limit = simple_limit if simple else complex_limit
    if explicit_limit:
        char_limit = max(120, min(complex_limit, int(explicit_limit.group(1))))
        simple = True
    # 岗位输出以中文为主，按近似 1 字/ token 限制，给 Markdown 结构留少量余量。
    max_tokens = max(192, min(2048, int(char_limit) + 64))
    try:
        generation = copy.copy(getattr(agent.llm, "gen_cfg", None))
        if generation is not None:
            generation.max_new_tokens = max_tokens
    except Exception:
        generation = None
    suffix = (
        f"本次回答最多 {char_limit} 个中文字符；"
        "优先给结论、证据和直接可执行项，避免重复岗位通则。"
    )
    return generation, suffix, char_limit


def _trim_answer_to_budget(answer: str, char_limit: Optional[int]) -> str:
    if not answer or not char_limit or len(answer) <= char_limit:
        return answer
    limit = max(80, char_limit - 1)
    window = answer[: limit + 1]
    candidates = [
        window.rfind("\n\n"),
        window.rfind("\n"),
        window.rfind("。"),
        window.rfind("；"),
    ]
    cut = max(candidates)
    if cut < int(limit * 0.65):
        cut = limit
    return window[:cut].rstrip() + "…"


def _extractive_employee_answer(
    db: Session,
    *,
    user: User,
    saved_agent: Dict[str, Any],
    agent_row: SavedAgent,
    query: str,
) -> Dict[str, Any]:
    """Answer through the employee's own KB without requiring a generative LLM.

    The ReAct route is intentionally unavailable in extractive mode because it
    needs a model to choose tools.  A saved employee is still a RAG-backed
    identity, so its direct chat must remain useful in the default deployment:
    retrieve from the bound KB, apply the employee instructions, and return the
    same auditable evidence that the decision collaboration path uses.
    """
    from src.decision_auto import generate_decision_draft

    kb_row = (
        db.query(KnowledgeBase)
        .filter(KnowledgeBase.id == saved_agent["kb"]["id"])
        .first()
    )
    if kb_row is None:
        raise SavedAgentError("数字员工绑定的知识库不存在")

    pipeline = get_runtime_pipeline(
        user.id,
        {
            "id": kb_row.id,
            "collection_name": kb_row.collection_name,
        },
    )
    draft = generate_decision_draft(
        user=user,
        question=query,
        kb=kb_row,
        agent=agent_row,
        pipeline=pipeline,
    )
    _generation, _suffix, char_limit = _agent_request_controls(
        None, saved_agent, query
    )
    answer = _trim_answer_to_budget(draft.recommendation, char_limit)
    return {
        "answer": answer,
        "evidence": draft.evidence,
        "answer_mode": "extractive",
        "steps": 1,
        "tools_used": [],
        "truncated": False,
    }


def reset_agent_cache(user_id: Optional[str] = None) -> None:
    """清空 Agent 与工具缓存；保存 Agent 或 MCP 变更后调用。"""
    with _agent_lock:
        if user_id is None:
            _agent_cache.clear()
            _agent_tools_cache.clear()
            return
        for cache in (_agent_cache, _agent_tools_cache):
            for key in list(cache):
                owner = key[0] if isinstance(key, tuple) else key
                if owner == user_id:
                    cache.pop(key, None)


def _resolve_saved_agent(user_id: str, agent_id: Optional[str]):
    if not agent_id:
        return None
    from src.db.database import SessionLocal

    with SessionLocal() as db:
        try:
            return saved_agent_runtime(db, user_id, agent_id)
        except (SavedAgentError, KBError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/api/v1/agent/tools", tags=["Agent"])
async def list_agent_tools(
    kb_id: Optional[str] = Query(None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """列出当前知识库可用的内置工具。MCP 工具由对应服务单独发现。"""
    try:
        kb = None
        if kb_id:
            from src.kb_service import get_accessible_kb

            row, access_role = get_accessible_kb(db, current_user, kb_id)
            kb = {
                "id": row.id,
                "collection_name": row.collection_name,
                "owner_id": row.user_id,
                "access_role": access_role,
            }
        tools = await run_in_threadpool(
            _get_agent_tools,
            current_user.id,
            kb,
            None,
            _visible_groups(current_user),
        )
        items = [
            {"name": tool.name, "description": tool.description, "parameters": tool.parameters}
            for tool in tools.list_tools()
        ]
        return {"tools": items, "total": len(items)}
    except KBError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        logger.error("获取工具列表失败: %s", exc)
        raise HTTPException(status_code=500, detail="获取工具列表失败") from exc


class AgentChatRequest(BaseModel):
    query: str = Field(..., min_length=1)
    max_steps: Optional[int] = Field(None, ge=1, le=20)
    agent_id: Optional[str] = Field(None, max_length=36)


class TeamChatRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=4000)
    session_id: Optional[str] = Field(None, max_length=36)
    agent_ids: List[str] = Field(default_factory=list, max_length=3)
    event_summary: str = Field("", max_length=8000)
    amount: Optional[float] = Field(None, ge=0)
    decision_type: str = Field("business_event", max_length=80)
    action_mode: str = Field("assisted", max_length=20)
    source_channel: str = Field("agent_chat", max_length=40)


@router.post("/api/v1/agent/chat", tags=["Agent"])
def agent_chat_sync(
    body: AgentChatRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """同步 Agent 调用；保存 Agent 的知识范围和工具白名单会覆盖请求范围。"""
    run: Optional[AgentRun] = None
    try:
        saved_agent = _resolve_saved_agent(current_user.id, body.agent_id)
        agent_row = (
            db.query(SavedAgent)
            .filter(SavedAgent.id == body.agent_id, SavedAgent.user_id == current_user.id)
            .first()
            if body.agent_id
            else None
        )
        try:
            run = start_agent_run(
                db,
                user=current_user,
                agent=agent_row,
                kb_id=(saved_agent or {}).get("kb", {}).get("id"),
                input_text=body.query,
                trigger_type="agent_chat",
            )
        except AgentPolicyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if saved_agent:
            pipeline = get_runtime_pipeline(
                current_user.id,
                saved_agent.get("kb"),
            )
            if getattr(pipeline, "_is_extractive_mode", lambda: False)():
                result = _extractive_employee_answer(
                    db,
                    user=current_user,
                    saved_agent=saved_agent,
                    agent_row=agent_row,
                    query=body.query,
                )
                events = [
                    {
                        "event": "done",
                        "data": {
                            "answer": result["answer"],
                            "evidence": result["evidence"],
                            "steps": result["steps"],
                            "tools_used": result["tools_used"],
                            "answer_mode": result["answer_mode"],
                        },
                    }
                ]
                finish_agent_run(
                    db,
                    run=run,
                    events=events,
                    answer=result["answer"],
                    status="succeeded",
                    evidence=result["evidence"],
                    ledger_kind="agent_chat_extractive",
                )
                return {
                    **result,
                    "agent_id": body.agent_id,
                    "run_id": run.id,
                    "events": events,
                }
            agent = _get_agent(
                current_user.id,
                kb=saved_agent["kb"],
                saved_agent=saved_agent,
                allowed_groups=_visible_groups(current_user),
            )
        else:
            agent = _get_agent(
                current_user.id, allowed_groups=_visible_groups(current_user)
            )
        agent = _with_steps(agent, body.max_steps)

        events: List[Dict[str, Any]] = []
        steps = 0
        tools_used: List[str] = []
        answer = ""
        truncated = False
        generation, prompt_suffix, char_limit = _agent_request_controls(
            agent, saved_agent, body.query
        )
        for event in agent.run(
            body.query,
            stream=False,
            generation=generation,
            prompt_suffix=prompt_suffix,
        ):
            event_type = event.get("event")
            data = event.get("data")
            events.append({"event": event_type, "data": data})
            if event_type == "done":
                steps = int((data or {}).get("steps", 0))
                tools_used = list((data or {}).get("tools_used", []))
                answer = (data or {}).get("answer", "")
                truncated = bool((data or {}).get("truncated", False))
            elif event_type == "error":
                finish_agent_run(
                    db,
                    run=run,
                    events=events,
                    status="failed",
                    error_code="agent_runtime_error",
                    error_summary=str(data),
                )
                return {"error": str(data), "events": events}
        answer = _trim_answer_to_budget(answer, char_limit)
        finish_agent_run(
            db,
            run=run,
            events=events,
            answer=answer,
            status="succeeded",
            model_name=str(getattr(getattr(agent, "llm", None), "model_name", "") or ""),
        )
        return {
            "answer": answer,
            "steps": steps,
            "tools_used": tools_used,
            "truncated": truncated,
            "agent_id": body.agent_id,
            "run_id": run.id,
            "events": events,
        }
    except HTTPException as exc:
        if run is not None and run.status == "running":
            try:
                finish_agent_run(
                    db,
                    run=run,
                    events=locals().get("events", []),
                    status="failed",
                    error_code="agent_http_error",
                    error_summary=str(getattr(exc, "detail", exc)),
                )
            except Exception:
                db.rollback()
        raise
    except Exception as exc:  # noqa: BLE001
        if run is not None and run.status == "running":
            try:
                finish_agent_run(
                    db,
                    run=run,
                    events=locals().get("events", []),
                    status="failed",
                    error_code="agent_exception",
                    error_summary=f"{type(exc).__name__}: {exc}",
                )
            except Exception:
                db.rollback()
        logger.error("Agent 调用失败: %s", exc)
        raise HTTPException(status_code=500, detail="Agent 调用失败") from exc


@router.post("/api/v1/agent/team/chat", tags=["Agent"])
def agent_team_chat(
    body: TeamChatRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """统一团队入口：识别员工目录，或让匹配岗位自动认领业务问题。

    This is an advisory chat path. It records AgentRun and AgentDelegation
    traces but deliberately does not create a formal DecisionCase or execute
    an external write action.
    """
    try:
        from src.team_chat import run_team_chat

        return run_team_chat(
            db,
            user=current_user,
            query=body.query.strip(),
            event_summary=body.event_summary.strip(),
            amount=body.amount,
            decision_type=body.decision_type.strip() or "business_event",
            action_mode=body.action_mode.strip() or "assisted",
            source_channel=body.source_channel.strip() or "agent_chat",
            session_id=body.session_id,
            explicit_agent_ids=body.agent_ids,
        )
    except AgentPolicyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (SavedAgentError, KBError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        logger.error("团队聊天失败: %s", exc)
        raise HTTPException(status_code=500, detail="团队聊天失败") from exc


@router.get("/api/v1/agent-runs", tags=["数字员工运营"])
def list_agent_runs(
    agent_id: Optional[str] = Query(None),
    case_id: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    query = db.query(AgentRun).filter(AgentRun.user_id == current_user.id)
    if agent_id:
        query = query.filter(AgentRun.agent_id == agent_id)
    if case_id:
        query = query.filter(AgentRun.case_id == case_id)
    if status:
        query = query.filter(AgentRun.status == status.strip().lower())
    rows = query.order_by(AgentRun.started_at.desc()).limit(limit).all()
    return {"items": [agent_run_to_dict(row) for row in rows], "total": len(rows)}


@router.get("/api/v1/agent-runs/{run_id}", tags=["数字员工运营"])
def get_agent_run(
    run_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    row = (
        db.query(AgentRun)
        .filter(AgentRun.id == run_id, AgentRun.user_id == current_user.id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="运行记录不存在或无权访问")
    return agent_run_to_dict(row)


@router.get("/api/v1/agent-runs/metrics/summary", tags=["数字员工运营"])
def get_agent_run_metrics(
    agent_id: Optional[str] = Query(None),
    days: int = Query(30, ge=1, le=365),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    return agent_run_metrics(
        db, agent_id=agent_id, user_id=current_user.id, days=days
    )


@router.websocket("/api/v1/ws/agent")
async def websocket_agent(websocket: WebSocket):
    """Agent WebSocket：支持 request_id 隔离和同连接取消。"""
    from src.db.database import SessionLocal
    from src.team_auth import websocket_user

    with SessionLocal() as db:
        try:
            ws_user = websocket_user(websocket, db)
            user_id = ws_user.id
            allowed_groups = _visible_groups(ws_user)
        except PermissionError as exc:
            await websocket.close(code=1008, reason=str(exc))
            return
    await websocket.accept()

    tasks: set[asyncio.Task] = set()
    cancellations: Dict[str, threading.Event] = {}

    async def send_event(event: Dict[str, Any], request_id: str) -> None:
        payload = dict(event)
        if request_id:
            payload["request_id"] = request_id
        await websocket.send_json(payload)

    async def drain(queue: asyncio.Queue, sentinel: object) -> None:
        while True:
            item = await queue.get()
            if item is sentinel:
                return

    async def serve(data: Dict[str, Any]) -> None:
        request_id = str(data.get("request_id") or uuid.uuid4())
        cancel_event = cancellations[request_id]
        query = str(data.get("query") or "").strip()
        max_steps = data.get("max_steps")
        if max_steps is not None and (
            not isinstance(max_steps, int)
            or isinstance(max_steps, bool)
            or not 1 <= max_steps <= 20
        ):
            await send_event(
                {"event": "error", "data": "max_steps 必须在 1 到 20 之间"}, request_id
            )
            return
        try:
            saved_agent = _resolve_saved_agent(user_id, data.get("agent_id"))
        except HTTPException as exc:
            await send_event({"event": "error", "data": exc.detail}, request_id)
            return
        run_id: Optional[str] = None
        from src.db.database import SessionLocal

        with SessionLocal() as run_db:
            run_user = run_db.query(User).filter(User.id == user_id).first()
            agent_row = (
                run_db.query(SavedAgent)
                .filter(
                    SavedAgent.id == data.get("agent_id"),
                    SavedAgent.user_id == user_id,
                )
                .first()
                if data.get("agent_id")
                else None
            )
            try:
                run = start_agent_run(
                    run_db,
                    user=run_user,
                    agent=agent_row,
                    kb_id=(saved_agent or {}).get("kb", {}).get("id"),
                    input_text=query,
                    trigger_type="agent_websocket",
                    session_id=request_id,
                )
                run_id = run.id
            except AgentPolicyError as exc:
                await send_event({"event": "error", "data": str(exc)}, request_id)
                return
        if cancel_event.is_set():
            await send_event({"event": "cancelled", "data": None}, request_id)
            return

        queue: asyncio.Queue = asyncio.Queue(maxsize=256)
        sentinel = object()
        loop = asyncio.get_running_loop()

        def produce() -> None:
            try:
                if saved_agent:
                    agent = _get_agent(
                        user_id,
                        kb=saved_agent["kb"],
                        saved_agent=saved_agent,
                        allowed_groups=allowed_groups,
                    )
                else:
                    agent = _get_agent(
                        user_id, allowed_groups=allowed_groups
                    )
                agent = _with_steps(agent, max_steps)
                generation, prompt_suffix, char_limit = _agent_request_controls(
                    agent, saved_agent, query
                )
                for event in agent.run(
                    query,
                    stream=True,
                    generation=generation,
                    prompt_suffix=prompt_suffix,
                ):
                    if cancel_event.is_set():
                        break
                    if event.get("event") == "done":
                        payload = dict(event)
                        data = dict(payload.get("data") or {})
                        data["answer"] = _trim_answer_to_budget(
                            str(data.get("answer") or ""), char_limit
                        )
                        payload["data"] = data
                        event = payload
                    asyncio.run_coroutine_threadsafe(queue.put(event), loop).result()
            except Exception as exc:  # noqa: BLE001
                asyncio.run_coroutine_threadsafe(
                    queue.put({"event": "error", "data": str(exc)}), loop
                ).result()
            finally:
                asyncio.run_coroutine_threadsafe(queue.put(sentinel), loop).result()

        threading.Thread(target=produce, daemon=True).start()
        gate = get_llm_gate()
        collected: List[Dict[str, Any]] = []
        run_answer = ""
        try:
            if gate is not None:
                await gate.__aenter__()
            while True:
                event = await queue.get()
                if event is sentinel:
                    if cancel_event.is_set():
                        await send_event(
                            {"event": "cancelled", "data": None}, request_id
                        )
                    break
                if cancel_event.is_set():
                    asyncio.create_task(drain(queue, sentinel))
                    await send_event({"event": "cancelled", "data": None}, request_id)
                    return
                collected.append(event)
                if event.get("event") == "done":
                    run_answer = str((event.get("data") or {}).get("answer") or "")
                await send_event(event, request_id)
        finally:
            if gate is not None:
                await gate.__aexit__(None, None, None)
            if run_id:
                with SessionLocal() as run_db:
                    finished = run_db.query(AgentRun).filter_by(id=run_id).first()
                    if finished is not None:
                        finish_agent_run(
                            run_db,
                            run=finished,
                            events=collected,
                            answer=run_answer,
                            status="cancelled" if cancel_event.is_set() else "succeeded",
                            model_name="",
                        )

    try:
        while True:
            data = await websocket.receive_json()
            if data.get("event") == "cancel":
                request_id = str(data.get("request_id") or "")
                event = cancellations.get(request_id)
                if event is not None:
                    event.set()
                continue
            query = str(data.get("query") or "").strip()
            if not query:
                await send_event(
                    {"event": "error", "data": "query is required"},
                    str(data.get("request_id") or ""),
                )
                continue
            request_id = str(data.get("request_id") or uuid.uuid4())
            data["request_id"] = request_id
            cancellations[request_id] = threading.Event()
            task = asyncio.create_task(serve(data))
            tasks.add(task)
            task.add_done_callback(
                lambda done, rid=request_id: (
                    tasks.discard(done), cancellations.pop(rid, None)
                )
            )
    except WebSocketDisconnect:
        logger.info("Agent WebSocket 客户端断开")
    except Exception as exc:  # noqa: BLE001
        logger.error("Agent WebSocket 异常: %s", exc, exc_info=True)
        try:
            await websocket.send_json({"event": "error", "data": "Agent 连接异常"})
        except Exception:  # noqa: BLE001
            pass
    finally:
        for event in cancellations.values():
            event.set()
        for task in tasks:
            task.cancel()


__all__ = ["reset_agent_cache", "router"]
