"""问答 / 检索 / 文档管理路由。

端点：
- GET  /api/v1/documents
- GET  /api/v1/documents/{doc_id}/chunks
- POST /api/v1/search
- POST /api/v1/chat          （同步 RAG 问答）
- POST /api/v1/ingest        （单文件入库）
- POST /api/v1/ingest/dir    （目录批量入库）
- WS   /ws/chat              （兼容旧前端）

WS 聊天处理器复用单例 Pipeline；模型并发由提供方内部的
``LLMConcurrencyGate`` 统一控制，路由层不再重复获取同一把闸。
"""
from __future__ import annotations

import asyncio
import hashlib
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from api.deps import (
    get_decision_provider,
    get_runtime_config,
    get_runtime_pipeline,
    get_splitter,
)
from api.routes.chat_ingest import (
    _commit_ingestion_metadata as _commit_ingestion_metadata,
    _group_chunks_by_source as _group_chunks_by_source,
    _parse_datetime_safe as _parse_datetime_safe,
    _partition_changed_sources as _partition_changed_sources,
    _preserve_existing_governance as _preserve_existing_governance,
    _register_documents as _register_documents,
    _replace_changed_sources,
    _source_content_hash as _source_content_hash,
    _stage_document_versions,
    _sync_document_assets as _sync_document_assets,
)
from src.data_quality import run_data_pipeline
from src.acl import apply_acl_template
from src.db.database import SessionLocal, get_db
from src.db.models import (
    KnowledgeGap,
    User,
)
from src.document_loader import load_document, load_directory
from src.document_meta import enrich_directory, enrich_file
from src.factories import TenantAwareFactory
from src.circuit_breaker import CircuitBreakerOpenError
from src.http_client import RemoteServiceError
from src.llm_concurrency import (
    LLMConcurrencyLimitError,
    LLMConcurrencyTimeoutError,
)
from src.memory import SESSION_MEMORY
from src.middleware.audit import AuditAction, get_audit_logger
from src.middleware.identity import get_current_user
from src.monitoring.metrics import metrics_collector
from src.rag_pipeline import RAGPipeline
from src.rate_limit import limiter
from src.team_auth import require_editor
from src.utils import SUPPORTED_EXTENSIONS, ensure_dir, get_logger, resolve_path

logger = get_logger("api.routes.chat")

router = APIRouter()


_GENERATION_UNAVAILABLE_ERRORS = (
    TimeoutError,
    RemoteServiceError,
    CircuitBreakerOpenError,
    LLMConcurrencyLimitError,
    LLMConcurrencyTimeoutError,
)


def _generation_failure_code(exc: BaseException) -> str:
    """Return a stable, non-sensitive code for audit and UI troubleshooting."""
    if isinstance(exc, CircuitBreakerOpenError):
        return "generation_circuit_open"
    if isinstance(exc, LLMConcurrencyLimitError):
        return "generation_capacity_exhausted"
    if isinstance(exc, LLMConcurrencyTimeoutError):
        return "generation_queue_timeout"
    if isinstance(exc, TimeoutError):
        return "generation_timeout"
    if isinstance(exc, RemoteServiceError):
        return "generation_backend_unavailable"
    return "internal_error"


def _generation_failure_http(exc: BaseException) -> Optional[HTTPException]:
    """Translate an expected dependency outage into a safe HTTP 503."""
    if not isinstance(exc, _GENERATION_UNAVAILABLE_ERRORS):
        return None

    code = _generation_failure_code(exc)
    retry_after = "10"
    if isinstance(exc, LLMConcurrencyLimitError):
        retry_after = "5"
    elif isinstance(exc, CircuitBreakerOpenError):
        retry_after = str(max(1, min(60, int(exc.remaining_timeout) + 1)))
    elif isinstance(exc, LLMConcurrencyTimeoutError):
        retry_after = "15"

    messages = {
        "generation_capacity_exhausted": "生成服务当前繁忙，请稍后重试",
        "generation_queue_timeout": "等待生成服务超时，请稍后重试",
        "generation_timeout": "生成请求超时，请稍后重试",
        "generation_circuit_open": (
            "生成模型暂时不可用，服务已停止重试；请稍后重试或切换摘录模式"
        ),
        "generation_backend_unavailable": (
            "生成依赖暂时不可用，服务已停止重试；请稍后重试或切换摘录模式"
        ),
    }
    return HTTPException(
        status_code=503,
        detail=messages.get(code, "服务暂时不可用，请稍后重试"),
        headers={
            "Retry-After": retry_after,
            "X-Zhige-Error-Code": code,
        },
    )


def _ingest_guard_provider(cfg: Dict[str, Any]):
    """入库门禁用的 d1 决策 provider。

    仅在 ``data_quality.ingest_guard.enabled`` 打开时才去取 provider ——
    未启用时返回 ``None``，``run_data_pipeline`` 会整体跳过门禁（零开销）。
    """
    try:
        gcfg = (cfg.get("data_quality", {}) or {}).get("ingest_guard", {}) or {}
        if not gcfg.get("enabled"):
            return None
        return get_decision_provider()
    except Exception as exc:  # noqa: BLE001 - 取值失败就相当于门禁关闭
        logger.warning("获取入库门禁 provider 失败（已跳过门禁）: %s", exc)
        return None

# 上传流式写盘的缓冲大小（1 MiB）
_UPLOAD_CHUNK_SIZE = 1024 * 1024


def _is_websocket_disconnect_error(exc: BaseException) -> bool:
    """Recognize close/disconnect errors without hiding real server faults."""
    if isinstance(exc, WebSocketDisconnect):
        return True
    message = str(exc).lower()
    markers = (
        "cannot call \"send\" once a close message has been sent",
        "clientdisconnected",
        "websocketdisconnected",
        "websocket is not connected",
        "connection closed",
        "connection is closed",
        "disconnect",
    )
    return any(marker in message for marker in markers)


def _query_audit_fingerprint(query: str) -> Dict[str, Any]:
    """Build a correlatable audit value without persisting user text.

    Chat questions commonly contain contract values, personal data, or trade
    secrets. A short hash supports incident correlation; character count and
    citation count support operational analysis without exposing the content.
    """
    raw = (query or "").encode("utf-8", errors="replace")
    return {
        "query_chars": len(query or ""),
        "query_sha256_16": hashlib.sha256(raw).hexdigest()[:16],
    }


def _allowed_groups(user: User) -> Optional[List[str]]:
    """用户的可见分组：全员 ``*`` 恒可见，另加其所属部门。

    与数据层 acl 约定配套（文档 metadata.acl 为 ``*`` 或单分组名）；
    返回 None 表示该用户不做 ACL 过滤（仅当配置关闭 acl_filter 时生效）。
    """
    groups = {"*"}
    dept = str(getattr(user, "department", "") or "").strip()
    if dept:
        groups.add(dept)
    return sorted(groups)


def _detect_answer_conflicts(
    pipeline: RAGPipeline,
    query: str,
    user: User,
    kb: Optional[Dict[str, Any]],
    raw_hits: List[Any],
    cfg: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Inspect a wider evidence set so a conflicting source is not hidden by top-k."""
    from src.conflict_detection import detect_conflicts

    conflict_cfg = cfg.get("conflicts") or {}
    if not conflict_cfg.get("enabled", True):
        return []
    hits = list(raw_hits or [])
    try:
        scan_k = max(8, min(100, int(conflict_cfg.get("scan_top_k", 40) or 40)))
        hits.extend(
            pipeline.retrieve(
                query,
                top_k=scan_k,
                allowed_groups=_allowed_groups(user),
            )
        )
    except Exception as exc:  # noqa: BLE001 - conflict scan is advisory
        logger.info("冲突扩展扫描失败，使用已回答候选：%s", exc)
    by_key: Dict[str, Dict[str, Any]] = {}
    for hit in hits:
        metadata = dict(getattr(hit, "metadata", {}) or {})
        metadata.setdefault("kb_id", (kb or {}).get("id"))
        metadata.setdefault("kb_name", (kb or {}).get("name"))
        text = str(getattr(hit, "text", "") or "")
        key = str(getattr(hit, "id", "") or hashlib.sha1(text.encode("utf-8")).hexdigest())
        by_key.setdefault(key, {"id": key, "text": text, "metadata": metadata})
    return detect_conflicts(by_key.values())


def _load_session_history(
    db: Session,
    user_id: str,
    session_id: str,
    limit: int = 20,
) -> List[Dict[str, str]]:
    """读取多轮上下文；真实会话优先使用数据库中的共享历史。"""
    sid = (session_id or "default").strip() or "default"
    memory_history = SESSION_MEMORY.get_history(user_id, sid)
    if sid == "default":
        return memory_history

    try:
        from src.kb_service import KBError, list_messages

        rows = list_messages(db, user_id, sid, limit=max(2, int(limit)))
    except KBError:
        return memory_history
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取持久化会话历史失败，回退进程内记忆: %s", exc)
        return memory_history

    persisted = [
        {"role": str(row.role), "content": str(row.content or "")}
        for row in rows
        if row.role in {"user", "assistant"} and str(row.content or "").strip()
    ]
    return persisted or memory_history


def _record_knowledge_gap(
    db: Session,
    user: User,
    *,
    query: str,
    answer: str = "",
    kb_id: Optional[str] = None,
    session_id: Optional[str] = None,
    reason: str = "refused",
    detail: str = "",
) -> None:
    """把拒答沉淀成可处理的知识缺口，避免拒答后无人跟进。"""
    try:
        duplicate = (
            db.query(KnowledgeGap)
            .filter(
                KnowledgeGap.user_id == user.id,
                KnowledgeGap.query == query[:4000],
                KnowledgeGap.status == "open",
            )
            .first()
        )
        if duplicate is None:
            db.add(
                KnowledgeGap(
                    user_id=user.id,
                    kb_id=kb_id,
                    session_id=session_id,
                    query=query[:4000],
                    answer=(answer or "")[:8000],
                    reason=reason[:50],
                    detail=(detail or "")[:2000] or None,
                    status="open",
                )
            )
            db.commit()
    except Exception as exc:  # noqa: BLE001 - 缺口记录失败不得影响问答
        db.rollback()
        logger.warning("知识缺口记录失败（已忽略）: %s", exc)


def _safe_filename(filename: Optional[str]) -> str:
    """清洗上传文件名，拒绝路径遍历（``../x``、``a\\..\\b``、绝对路径等）。"""
    if not filename:
        raise HTTPException(status_code=400, detail="文件名不能为空")
    name = Path(filename).name.strip()
    if not name or name in {".", ".."} or "\\" in filename or ".." in filename:
        raise HTTPException(status_code=400, detail=f"非法文件名: {filename!r}")
    return name


def _ensure_within(base: Path, target: Path) -> None:
    """确保 target 落在 base 目录内，防止任意目录读取。

    P5 审计修复：改用 ``Path.is_relative_to``。之前
    ``str(target).startswith(str(base))`` 没有路径分隔符语义，
    ``data/raw2`` 可以绕过 ``data/raw`` 的校验。
    """
    base_resolved = base.resolve()
    target_resolved = target.resolve()
    if not target_resolved.is_relative_to(base_resolved):
        raise HTTPException(
            status_code=403,
            detail=f"仅允许访问上传目录内的路径（{base_resolved}）",
        )


def _get_upload_limit_mb(cfg: Dict[str, Any]) -> int:
    """上传大小上限（MB），读 ui.max_upload_mb 配置（后端强制执行）。"""
    return int(cfg.get("ui", {}).get("max_upload_mb", 50) or 50)


def _save_upload_stream(file: UploadFile, dest: Path, max_bytes: int) -> int:
    """流式写盘并累计校验大小，超限抛 413 并清理半成品文件（同步，供线程池调用）。

    P5 审计修复：之前 ``await file.read()`` 把整个上传一次性读进内存且无
    大小上限，一个 2GB 的 POST 即可打爆进程内存。
    """
    size = 0
    try:
        with open(dest, "wb") as out:
            while True:
                chunk = file.file.read(_UPLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"文件超过大小上限（{max_bytes // (1024 * 1024)} MB）",
                    )
                out.write(chunk)
    except HTTPException:
        dest.unlink(missing_ok=True)
        raise
    except Exception:
        dest.unlink(missing_ok=True)
        raise
    return size


def _check_extension(filename: str) -> str:
    """校验扩展名在白名单内（写盘之前拒绝，避免垃圾文件落盘）。"""
    ext = Path(filename).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的文件类型 {ext}，仅支持：{sorted(SUPPORTED_EXTENSIONS)}",
        )
    return ext




# =========================== Search ===========================
class SearchBody(BaseModel):
    """POST /api/v1/search 请求体。"""

    query: str
    # 同 ChatRequest：缺省走 None，由服务端回落到 retrieval.top_k
    top_k: Optional[int] = Field(
        None, ge=1, le=100, description="检索 Top-K；缺省用配置里的 retrieval.top_k"
    )
    kb_id: Optional[str] = Field(None, description="在指定知识库内检索，缺省为默认知识库")
    kb_ids: List[str] = Field(
        default_factory=list,
        max_length=50,
        description="跨知识库检索范围；与 all_kbs 二选一",
    )
    all_kbs: bool = Field(False, description="检索当前用户有权限访问的全部知识库")


@router.post("/api/v1/search", tags=["文档"])
@limiter.limit("60/minute")
async def search_documents(
    request: Request,
    body: SearchBody,
    current_user: User = Depends(get_current_user),
) -> Dict[str, Any]:
    """语义检索文档（仅返回 active 且用户有权可见的分块）。需要认证。"""
    user: User = current_user
    start = time.perf_counter()
    try:
        cfg = get_runtime_config()
        retrieval_cfg = cfg.get("retrieval", {})
        # 缺省回落：retrieval.top_k 是 top_k 的唯一真值来源
        top_k = body.top_k or int(retrieval_cfg.get("top_k", 8) or 8)

        def _query_store(kb: Dict[str, Any], query_k: int) -> List[Any]:
            from src.vector_store import build_security_where

            store = TenantAwareFactory.get_chroma_store_by_name(
                kb["collection_name"], cfg
            )
            acl_groups = (
                _allowed_groups(user)
                if retrieval_cfg.get("acl_filter", True)
                else None
            )
            where = build_security_where(
                status_filter=bool(retrieval_cfg.get("status_filter", True)),
                acl_groups=acl_groups,
            )
            hits = store.query(query_text=body.query, top_k=query_k, where=where)
            # 旧索引兼容回退：只撤掉 doc_status，ACL 必须继续下发。
            legacy_status_index = False
            if (
                not hits
                and where is not None
                and retrieval_cfg.get("status_filter_fallback", True)
            ):
                probe = getattr(store, "has_doc_status_metadata", None)
                if callable(probe):
                    try:
                        legacy_status_index = not bool(probe())
                    except Exception as probe_exc:
                        logger.warning(
                            "无法确认文档状态元数据，禁用检索回退：%s", probe_exc
                        )
            if not hits and where is not None and legacy_status_index:
                hits = store.query(
                    query_text=body.query,
                    top_k=query_k,
                    where=build_security_where(
                        status_filter=False,
                        acl_groups=acl_groups,
                    ),
                )
            return hits

        federated = bool(body.all_kbs or body.kb_ids)
        if federated:
            from src.federated_search import annotate_kb, fuse_federated_hits
            from src.kb_service import ensure_default_kb, list_accessible_kbs

            db = SessionLocal()
            try:
                accessible = list_accessible_kbs(db, user)
                if not accessible:
                    ensure_default_kb(db, user.id, cfg)
                    accessible = list_accessible_kbs(db, user)
                access_by_id = {kb.id: (kb, role) for kb, role in accessible}
                if body.kb_ids:
                    unknown = [item for item in body.kb_ids if item not in access_by_id]
                    if unknown:
                        raise HTTPException(
                            status_code=403,
                            detail="无权访问部分知识库：" + ", ".join(unknown),
                        )
                    selected = [access_by_id[item][0] for item in dict.fromkeys(body.kb_ids)]
                else:
                    selected = [kb for kb, _role in accessible]
                kb_payloads = [
                    {
                        "id": kb.id,
                        "name": kb.name,
                        "collection_name": kb.collection_name,
                        "owner_id": kb.user_id,
                    }
                    for kb in selected
                ]
            finally:
                db.close()

            # Quotas are tenant-scoped: charge each distinct owner once per query.
            from src.tenant_quota import check_tenant_quota

            for owner_id in dict.fromkeys(kb["owner_id"] for kb in kb_payloads):
                decision = check_tenant_quota(owner_id, "search")
                if not decision.allowed:
                    raise HTTPException(
                        status_code=429,
                        detail="部分知识库所属租户已达到检索配额，请稍后重试",
                        headers={"Retry-After": str(max(1, decision.retry_after))},
                    )

            per_kb_k = max(top_k * 2, top_k)
            tasks = [
                run_in_threadpool(_query_store, kb, per_kb_k)
                for kb in kb_payloads
            ]
            settled = await asyncio.gather(*tasks, return_exceptions=True)
            ranked_lists: List[List[Any]] = []
            warnings: List[Dict[str, str]] = []
            for kb, result in zip(kb_payloads, settled):
                if isinstance(result, BaseException):
                    logger.warning("联合检索：知识库 %s 失败：%s", kb["id"], result)
                    warnings.append({"kb_id": kb["id"], "kb_name": kb["name"], "error": "检索失败"})
                    continue
                ranked_lists.append(annotate_kb(result or [], kb))
            fused_hits = fuse_federated_hits(ranked_lists, limit=top_k)
            kb_names = {kb["id"]: kb["name"] for kb in kb_payloads}
            response_hits = []
            for hit in fused_hits:
                metadata = dict(hit.metadata or {})
                response_hits.append(
                    {
                        "id": hit.id,
                        "text": hit.text[:500],
                        "score": metadata.get("_raw_score", hit.score),
                        "rrf_score": metadata.get("_federated_rrf_score", hit.score),
                        "rrf_rank": metadata.get("_federated_rank"),
                        "kb_id": metadata.get("kb_id"),
                        "kb_name": metadata.get("kb_name") or kb_names.get(metadata.get("kb_id")),
                        "duplicate_kbs": metadata.get("_duplicate_kb_ids", []),
                        "metadata": metadata,
                    }
                )
            metrics_collector.record_request(
                "POST", "/api/v1/search", 200, time.perf_counter() - start
            )
            from src.conflict_detection import detect_conflicts

            conflicts = detect_conflicts(response_hits)
            return {
                "query": body.query,
                "mode": "federated",
                "kb_id": None,
                "kb_ids": [kb["id"] for kb in kb_payloads],
                "knowledge_bases": kb_payloads,
                "hits": response_hits,
                "total": len(response_hits),
                "warnings": warnings,
                "conflicts": conflicts,
                "fusion": {"method": "rrf", "k": 60, "deduplicated": True},
            }

        kb = _resolve_kb(user, cfg, body.kb_id, quota_scope="search")
        hits = await run_in_threadpool(_query_store, kb, top_k)
        metrics_collector.record_request(
            "POST", "/api/v1/search", 200, time.perf_counter() - start
        )
        from src.conflict_detection import detect_conflicts

        hit_payloads = [
            {
                "id": h.id,
                "text": h.text[:500],
                "score": h.score,
                "metadata": h.metadata,
            }
            for h in hits
        ]
        return {
            "query": body.query,
            "mode": "single",
            "kb_id": kb["id"],
            "hits": hit_payloads,
            "conflicts": detect_conflicts(hit_payloads),
            "total": len(hits),
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("检索失败: %s", exc)
        raise HTTPException(status_code=500, detail=str(exc))


# =========================== Sync Chat ===========================
class ChatRequest(BaseModel):
    """POST /api/v1/chat 请求体（非流式）。"""

    query: str = Field(..., min_length=1, description="查询文本，不能为空")
    # 缺省用 None（而非写死 4）：让服务端回落到 ``retrieval.top_k``。
    # 写死默认值会让 ``config.yaml`` 里的 top_k 对接口调用完全失效 ——
    # 用户改了配置却毫无察觉，属于"配置显示生效、运行实际没变"的假象。
    top_k: Optional[int] = Field(
        None, ge=1, le=50, description="检索 Top-K；缺省用配置里的 retrieval.top_k"
    )
    session_id: str = Field("", description="会话 ID；同一会话的多轮问答共享即时记忆")
    kb_id: Optional[str] = Field(None, description="在指定知识库内检索，缺省为默认知识库")
    direct: bool = Field(False, description="true=直连 LLM 通用问答，跳过知识库检索")


@router.post("/api/v1/chat", tags=["问答"])
@limiter.limit("60/minute")
def chat_sync(
    request: Request,
    body: ChatRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """同步问答（非流式）。需要认证。复用全局 Pipeline + LLM 单例。

    说明：必须是 ``def``（而非 ``async def``）——``pipeline.answer`` 内含
    分钟级的阻塞 LLM 推理，放在 async 端点里会把整个事件循环卡死，
    FastAPI 会自动把 ``def`` 端点调度到线程池。

    上下文与记忆：
    - 即时记忆：``session_id`` 相同的请求共享最近几轮对话（SessionMemory）；
    - 长期记忆：用户消息中的"记住……"显式指令写入 long_term_memories；
    - 检索记忆：由 pipeline 实时召回；
    - ACL：检索仅召回用户可见分组的分块。
    """
    user: User = current_user
    start = time.perf_counter()
    try:
        # 指定知识库时在该库内检索，否则用默认库（行为与之前一致）
        kb = _resolve_kb(
            user,
            get_runtime_config(),
            body.kb_id,
            quota_scope="chat",
        )
        pipeline = get_runtime_pipeline(
            user_id=(kb or {}).get("owner_id") or user.id, kb=kb
        )
        session_id = (body.session_id or "").strip() or "default"

        # 长期记忆：显式"记住"指令先行落库（替身 pipeline / 存储缺失时静默跳过）
        memories_written: List[Dict[str, str]] = []
        lt_store = getattr(pipeline, "long_term_store", None)
        if lt_store is not None:
            for key, value in lt_store.maybe_remember_from_message(user.id, body.query):
                memories_written.append({"key": key, "value": value})

        # 即时记忆：取当前会话窗口
        history = _load_session_history(db, user.id, session_id)

        result = pipeline.answer(
            body.query,
            top_k=body.top_k,
            history=history,
            user_id=user.id,
            allowed_groups=_allowed_groups(user),
            direct=body.direct,
        )
        conflicts = (
            []
            if body.direct
            else _detect_answer_conflicts(
                pipeline,
                body.query,
                user,
                kb,
                result.raw_hits or [],
                get_runtime_config(),
            )
        )
        if conflicts and isinstance(result.verification, dict):
            result.verification = {**result.verification, "conflicts": conflicts}

        # 回写即时记忆（user + assistant 各一条）
        SESSION_MEMORY.append(user.id, session_id, "user", body.query)
        SESSION_MEMORY.append(user.id, session_id, "assistant", result.answer or "")

        # 会话持久化：session_id 指向真实会话时把本轮问答落库（供会话列表与历史回看）。
        # 前端自由传入的 id 取不到会话记录 → 静默跳过，不影响问答本身。
        if body.session_id and session_id != "default":
            try:
                from src.kb_service import KBError, append_message

                append_message(db, user.id, session_id, "user", body.query)
                append_message(
                    db,
                    user.id,
                    session_id,
                    "assistant",
                    result.answer or "",
                    result.sources,
                    verification=result.verification,
                    timings=result.timings,
                )
            except KBError:
                pass
            except Exception as exc:  # noqa: BLE001
                logger.warning("会话消息落库失败（已忽略）: %s", exc)

        verification = result.verification or {}
        if isinstance(verification, dict) and verification.get("refused"):
            _record_knowledge_gap(
                db,
                user,
                query=body.query,
                answer=result.answer or "",
                kb_id=(kb or {}).get("id"),
                session_id=session_id if session_id != "default" else None,
                reason="refused",
                detail=str(verification.get("status") or ""),
            )

        # 审计 + 指标：问答成功（审计失败不得影响问答本身）
        try:
            get_audit_logger().log(
                action=AuditAction.CHAT_QUERY,
                user_id=user.id,
                resource=(kb or {}).get("id") or "default",
                details={
                    **_query_audit_fingerprint(body.query),
                    "cited": len(result.sources or []),
                },
                db=db,
            )
        except Exception:  # noqa: BLE001
            logger.debug("审计记录失败（已忽略）", exc_info=True)
        metrics_collector.record_request(
            "POST", "/api/v1/chat", 200, time.perf_counter() - start
        )

        return {
            "answer": result.answer,
            "sources": result.sources,
            "timings": result.timings,
            "verification": result.verification,
            "conflicts": conflicts,
            "session_id": session_id,
            "kb_id": (kb or {}).get("id"),
            "memories_written": memories_written,
        }
    except HTTPException:
        raise
    except Exception as exc:
        code = _generation_failure_code(exc)
        status_code = 503 if code != "internal_error" else 500
        logger.error(
            "同步问答失败: error_type=%s, code=%s, status=%s",
            type(exc).__name__,
            code,
            status_code,
        )
        try:
            get_audit_logger().log(
                action=AuditAction.CHAT_QUERY,
                user_id=user.id,
                success=False,
                error_message=code,
                db=db,
            )
        except Exception:  # noqa: BLE001
            pass
        metrics_collector.record_request(
            "POST", "/api/v1/chat", status_code, time.perf_counter() - start
        )
        dependency_error = _generation_failure_http(exc)
        if dependency_error is not None:
            raise dependency_error from exc
        raise HTTPException(
            status_code=500,
            detail="问答处理失败，请稍后重试",
        ) from exc


# =========================== Ingest ===========================
def _resolve_kb(
    user: User,
    cfg: Dict[str, Any],
    kb_id: Optional[str],
    required_role: str = "viewer",
    quota_scope: Optional[str] = None,
) -> Dict[str, Any]:
    """解析本次写入的目标知识库。

    返回**脱离 ORM 会话的普通 dict**（id / name / collection_name）——
    直接把 ORM 对象带出 ``SessionLocal()`` 会在属性访问时抛
    ``DetachedInstanceError``。

    ``kb_id`` 为空时落到默认知识库（保证老客户端行为不变）。
    """
    from src.db.database import SessionLocal
    from src.kb_service import KBError, ensure_default_kb, get_accessible_kb

    db = SessionLocal()
    try:
        if kb_id:
            try:
                kb, access_role = get_accessible_kb(db, user, kb_id, required_role)
            except KBError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
        else:
            kb = ensure_default_kb(db, user.id, cfg)
            access_role = "owner"
        resolved = {
            "id": kb.id,
            "name": kb.name,
            "collection_name": kb.collection_name,
            "owner_id": kb.user_id,
            "access_role": access_role,
        }
        if quota_scope:
            from src.tenant_quota import check_tenant_quota

            decision = check_tenant_quota(kb.user_id, quota_scope)
            if not decision.allowed:
                raise HTTPException(
                    status_code=429,
                    detail=(
                        "当前租户已达到"
                        + ("每分钟" if decision.window == "minute" else "每日")
                        + "配额，请稍后重试"
                    ),
                    headers={
                        "Retry-After": str(max(1, decision.retry_after)),
                        "X-Zhige-Error-Code": "tenant_quota_exceeded",
                        "X-Zhige-Quota-Scope": decision.scope,
                        "X-Zhige-Quota-Window": decision.window,
                    },
                )
        return resolved
    finally:
        db.close()


def _resolve_ingest_acl_template(
    user: User,
    kb_id: str,
    template_id: Optional[str],
) -> Optional[Dict[str, Any]]:
    """Resolve a knowledge-base ACL template in a short-lived DB session."""
    if not template_id:
        return None
    from api.routes.acl import resolve_acl_template

    db = SessionLocal()
    try:
        return resolve_acl_template(db, user, kb_id, template_id)
    finally:
        db.close()


def _maybe_trigger_kg_build(
    user_id: str,
    cfg: Dict[str, Any],
    *,
    collection_name: str = "",
    kb_id: str = "",
) -> None:
    """入库后按需异步构建知识图谱（P1-6）。

    仅在 knowledge_graph.enabled 且 auto_build_on_ingest 同时开启，
    并且存在可用的生成式 LLM 时提交后台任务。extractive（无 LLM）模式、
    LLM 未就绪、raw 目录不存在时静默跳过，绝不影响入库主链路。

    共享原文模式（``RAW_STORAGE_BACKEND=postgres``）没有本地 raw 目录，
    图谱任务改为从共享 ``rag_chunks`` 表中读取该知识库的 active 分块。
    """
    kg_cfg = cfg.get("knowledge_graph") or {}
    if not kg_cfg.get("enabled") or not kg_cfg.get("auto_build_on_ingest"):
        return
    try:
        pipeline = get_runtime_pipeline(user_id=user_id)
        if pipeline._is_extractive_mode():
            logger.info("KG 自动构建跳过：extractive 模式无生成式 LLM")
            return
        pipeline.ensure_llm()
        llm = pipeline.llm
    except Exception as exc:  # noqa: BLE001 - LLM 未就绪不影响入库
        logger.warning("KG 自动构建跳过（LLM 未就绪）: %s", exc)
        return
    if llm is None:
        return
    from src.raw_storage import raw_storage_backend

    shared_raw = raw_storage_backend(cfg) == "postgres"
    raw_dir = None
    if shared_raw:
        if not collection_name:
            return
        job_meta = {
            "collection_name": collection_name,
            "kb_id": kb_id,
            "user_id": user_id,
            "owner_id": user_id,
        }
        job_label = "知识图谱自动构建"
    else:
        raw_dir = resolve_path(cfg.get("paths", {}).get("raw_docs", "data/raw")) / user_id[:8]
        if not raw_dir.exists():
            return
        job_meta = {"dir": str(raw_dir), "user_id": user_id, "owner_id": user_id}
        job_label = "知识图谱自动构建"
    try:
        from src.ingest_jobs import create_job, dispatch as _dispatch_job

        job_id = create_job("kg_build", job_label, job_meta)

        def _bg(reporter) -> Dict[str, Any]:
            reporter(0.05, "extract")
            kg = TenantAwareFactory.get_kg_store(user_id, cfg)
            if shared_raw:
                from scripts.build_kg import build_from_collection

                summary = build_from_collection(
                    collection_name,
                    llm=llm,
                    store=kg,
                    kb_id=kb_id,
                )
            else:
                from scripts.build_kg import build as _build_kg

                summary = _build_kg(input_dir=str(raw_dir), llm=llm, store=kg)
            reporter(1.0, "done")
            return summary

        _dispatch_job(_bg, job_id)
        logger.info(
            "已提交知识图谱后台构建任务 %s（%s）",
            job_id,
            collection_name if shared_raw else raw_dir,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("提交 KG 后台构建任务失败: %s", exc)



@router.post("/api/v1/ingest", tags=["文档"])
async def ingest_file(
    file: UploadFile = File(...),
    version: bool = False,
    kb_id: Optional[str] = Form(None),
    background: bool = Form(False, description="true=异步入库，立即返回job_id，后台解析+upsert"),
    change_note: str = Form("", description="变更说明，写入文档版本历史"),
    require_review: bool = Form(False, description="只生成待审核版本，不立即发布到检索"),
    acl_template_id: Optional[str] = Form(None, description="应用知识库内的文档 ACL 模板"),
    current_user: User = Depends(require_editor),
) -> Dict[str, Any]:
    """上传文件并入库。需要认证。

    ``kb_id`` 指定写入哪个知识库，缺省写入**默认知识库**（行为与之前一致）。
    每个知识库有独立的向量 collection，互不干扰。

    安全（P5 审计修复）：
    - 扩展名白名单在写盘前校验；
    - 流式写盘并强制执行 ``ui.max_upload_mb`` 大小上限；
    - 入库前清理同名文档的旧分块，避免内容更新后残留旧块。

    P1 异步入库：``background=true`` 时保存文件后立即返回
    ``{"job_id": ...}``，解析→分块→upsert 在后台线程池执行，
    通过 ``GET /api/v1/ingest/jobs/{job_id}`` 轮询进度（50MB文件不再超时）。
    """
    user: User = current_user
    pending_blob_id = ""
    staging_dir: Optional[Path] = None
    try:
        cfg = get_runtime_config()
        from src.raw_storage import raw_storage_backend

        safe_name = _safe_filename(file.filename)
        _check_extension(safe_name)
        _use_blob = raw_storage_backend(cfg) == "postgres"
        if _use_blob:
            # 共享原文模式下原文只落 PostgreSQL；上传暂存使用每请求独立目录，
            # 避免并发上传同名文件互相覆盖，也不依赖 Pod 本地持久盘。
            staging_dir = Path(tempfile.mkdtemp(prefix="zhige-upload-"))
            temp_path = staging_dir / safe_name
        else:
            # 保存上传文件到用户隔离目录（文件名清洗，防路径遍历）
            raw_dir = resolve_path(cfg.get("paths", {}).get("raw_docs", "data/raw"))
            user_raw_dir = raw_dir / user.id[:8]
            ensure_dir(user_raw_dir)
            temp_path = user_raw_dir / safe_name

        max_bytes = _get_upload_limit_mb(cfg) * 1024 * 1024
        await run_in_threadpool(_save_upload_stream, file, temp_path, max_bytes)

        # P1 异步入库：background=true 时落盘后即返，后台线程做重活
        if background:
            from src.ingest_jobs import (
                create_job,
                dispatch as _dispatch_job,
            )
            from src.raw_storage import store_pending_blob

            _kb_early = _resolve_kb(
                user,
                cfg,
                kb_id,
                required_role="editor",
                quota_scope="ingest",
            )
            _acl_policy = _resolve_ingest_acl_template(
                user, _kb_early["id"], acl_template_id
            )
            _uid, _kbid, _cfg_snapshot = _kb_early["owner_id"], _kb_early["id"], dict(cfg)
            _orig_name = file.filename
            _tmp = str(temp_path)
            _blob_id = ""
            _job_meta = {
                "kb_id": _kbid,
                "kb_name": _kb_early.get("name", ""),
                "collection_name": _kb_early["collection_name"],
                "owner_id": _uid,
                "user_id": user.id,
                "actor_id": user.id,
                "change_note": change_note,
                "require_review": bool(require_review),
                "original_name": _orig_name or safe_name,
                "acl_template": _acl_policy,
            }
            if _use_blob:
                _content = await run_in_threadpool(temp_path.read_bytes)
                _job_db = SessionLocal()
                try:
                    with _job_db.begin():
                        _blob_id = store_pending_blob(
                            _job_db,
                            user_id=_uid,
                            kb_id=_kbid,
                            source=safe_name,
                            original_name=_orig_name or safe_name,
                            content=_content,
                            content_type=getattr(file, "content_type", None),
                        )
                        _job_meta["blob_id"] = _blob_id
                        job_id = create_job(
                            "file",
                            _orig_name or safe_name,
                            _job_meta,
                            session=_job_db,
                        )
                finally:
                    _job_db.close()
                temp_path.unlink(missing_ok=True)
            else:
                _job_meta["path"] = _tmp
                try:
                    job_id = create_job("file", _orig_name or safe_name, _job_meta)
                except Exception:
                    temp_path.unlink(missing_ok=True)
                    raise

            def _run_bg_file(reporter) -> Dict[str, Any]:
                from contextlib import nullcontext
                from pathlib import Path as _P

                reporter(0.1, "parse")
                _split = get_splitter(_cfg_snapshot)
                ocr_c = (_cfg_snapshot.get("document_loader", {}).get("ocr")) or {}
                xiaomi_c = (_cfg_snapshot.get("document_loader", {}).get("xiaomi")) or {}
                vision_c = (_cfg_snapshot.get("document_loader", {}).get("vision")) or {}
                if _blob_id:
                    from src.raw_storage import get_blob, materialize_blob

                    _blob_db = SessionLocal()
                    try:
                        _blob_row = get_blob(_blob_db, _blob_id)
                        if _blob_row is None:
                            raise RuntimeError(f"待入库原始文件不存在: {_blob_id}")
                        _blob_bytes = bytes(_blob_row.content or b"")
                        _blob_name = _blob_row.source or safe_name
                    finally:
                        _blob_db.close()
                    _parse_ctx = materialize_blob(_blob_bytes, _blob_name)
                else:
                    _parse_ctx = nullcontext(_P(_tmp))
                with _parse_ctx as _parse_path:
                    docs = enrich_file(
                        _parse_path,
                        default_acl=(
                            _acl_policy["acl"]
                            if _acl_policy
                            else _cfg_snapshot.get("data_quality", {}).get("default_acl", "*")
                        ),
                        ocr_cfg=ocr_c,
                        xiaomi_cfg=xiaomi_c,
                        vision_cfg=vision_c,
                    )
                    if not docs:
                        docs = load_document(
                            _parse_path,
                            pdf_engine=_cfg_snapshot["document_loader"].get("pdf_engine", "pdfplumber"),
                            encoding=_cfg_snapshot["document_loader"].get("encoding", "utf-8"),
                            ocr_cfg=ocr_c,
                            xiaomi_cfg=xiaomi_c,
                            vision_cfg=vision_c,
                        )
                    if _acl_policy:
                        apply_acl_template(docs, _acl_policy)
                    chunks, rep = run_data_pipeline(
                        docs, _cfg_snapshot, _split,
                        decision_provider=_ingest_guard_provider(_cfg_snapshot))
                    if _acl_policy:
                        apply_acl_template(chunks, _acl_policy)
                rep["docs"] = len(docs)
                rep["actor_id"] = user.id
                rep["change_note"] = change_note
                if _blob_id:
                    rep["raw_blob_id"] = _blob_id
                if not chunks:
                    raise RuntimeError(f"文件解析后没有可用内容: {rep.get('gate', {})}")
                for c in chunks:
                    c.metadata["kb_id"] = _kbid
                if require_review:
                    reporter(0.55, "stage_review")
                    versions = _stage_document_versions(
                        _uid,
                        _kbid,
                        chunks,
                        actor_id=user.id,
                        change_note=change_note,
                        report=rep,
                    )
                    reporter(0.95, "pending_review")
                    return {
                        "filename": _orig_name,
                        "docs": len(docs),
                        "chunks": len(chunks),
                        "ingested": 0,
                        "changed": 0,
                        "unchanged": 0,
                        "status": "pending_review",
                        "versions": versions,
                        "kb_id": _kbid,
                        "data_quality": rep,
                    }
                reporter(0.55, "upsert")
                _kb_info = {"id": _kbid,
                            "collection_name": _kb_early["collection_name"]}
                _store = TenantAwareFactory.get_chroma_store_by_name(
                    _kb_info["collection_name"], _cfg_snapshot)
                n, incremental = _replace_changed_sources(
                    store=_store,
                    user_id=_uid,
                    kb_id=_kbid,
                    chunks=chunks,
                    report=rep,
                )
                reporter(0.95, "invalidate")
                try:
                    from api.deps import get_runtime_pipeline as _grp
                    _grp(user_id=_uid, kb=_kb_early).invalidate_answer_cache()
                except Exception:
                    pass
                _maybe_trigger_kg_build(
                    _uid,
                    _cfg_snapshot,
                    collection_name=_kb_early["collection_name"],
                    kb_id=_kbid,
                )
                return {"filename": _orig_name, "docs": len(docs),
                        "chunks": len(chunks), "ingested": n,
                        "changed": incremental["changed"],
                        "unchanged": incremental["unchanged"],
                        "kb_id": _kbid, "data_quality": rep}

            def _bg_file(reporter) -> Dict[str, Any]:
                try:
                    return _run_bg_file(reporter)
                except Exception:
                    if _blob_id:
                        try:
                            from src.raw_storage import discard_pending_blob
                            discard_pending_blob(_blob_id)
                        except Exception:
                            pass
                    raise

            try:
                _dispatch_job(_bg_file, job_id)
            except Exception:
                # dispatch 失败（线程池关闭/队列拒绝）时不能在共享库留下
                # 永远不会被消费的 pending 原文。
                if _blob_id:
                    try:
                        from src.raw_storage import discard_pending_blob

                        discard_pending_blob(_blob_id)
                    except Exception:
                        pass
                raise
            return {"job_id": job_id, "status": "queued",
                    "filename": file.filename, "kb_id": _kb_early["id"],
                    "poll": f"/api/v1/ingest/jobs/{job_id}"}

        splitter = get_splitter(cfg)
        kb = _resolve_kb(
            user,
            cfg,
            kb_id,
            required_role="editor",
            quota_scope="ingest",
        )
        acl_policy = _resolve_ingest_acl_template(user, kb["id"], acl_template_id)

        def _parse_and_chunk() -> tuple:
            """数据层统一管线：元数据增强 → 深度清洗 → 去重 → 准入门 → 分块。

            标题/层级/更新时间/权限在 enrich_file 中抽取；过期/草稿/权限
            不清的内容被 DataGate 拒绝（拒绝原因返回给调用方便于整改）。
            """
            ocr_cfg = cfg.get("document_loader", {}).get("ocr") or {}
            xiaomi_cfg = cfg.get("document_loader", {}).get("xiaomi") or {}
            vision_cfg = cfg.get("document_loader", {}).get("vision") or {}
            docs = enrich_file(
                temp_path,
                default_acl=(
                    acl_policy["acl"]
                    if acl_policy
                    else cfg.get("data_quality", {}).get("default_acl", "*")
                ),
                ocr_cfg=ocr_cfg,
                xiaomi_cfg=xiaomi_cfg,
                vision_cfg=vision_cfg,
            )
            if not docs:
                docs = load_document(
                    temp_path,
                    pdf_engine=cfg["document_loader"].get("pdf_engine", "pdfplumber"),
                    encoding=cfg["document_loader"].get("encoding", "utf-8"),
                    ocr_cfg=ocr_cfg,
                    xiaomi_cfg=xiaomi_cfg,
                    vision_cfg=vision_cfg,
                )
            if acl_policy:
                apply_acl_template(docs, acl_policy)
            chunks, report = run_data_pipeline(
                docs, cfg, splitter, decision_provider=_ingest_guard_provider(cfg)
            )
            if acl_policy:
                apply_acl_template(chunks, acl_policy)
            report["docs"] = len(docs)
            return len(docs), chunks, report

        docs_count, all_chunks, report = await run_in_threadpool(_parse_and_chunk)
        if not all_chunks:
            temp_path.unlink(missing_ok=True)
            gate = report.get("gate", {})
            if gate.get("rejected"):
                raise HTTPException(
                    status_code=422,
                    detail=f"内容未通过数据准入门：{gate.get('reasons', {})} {gate.get('details', [])[:5]}",
                )
            raise HTTPException(status_code=400, detail="文件解析后没有可用内容")

        # 知识库隔离：写入目标知识库专属的 collection
        for c in all_chunks:
            c.metadata["kb_id"] = kb["id"]
        report["actor_id"] = user.id
        report["change_note"] = change_note
        from src.raw_storage import store_pending_blob

        if _use_blob:
            content = await run_in_threadpool(temp_path.read_bytes)
            blob_source = str((all_chunks[0].metadata or {}).get("source") or safe_name)
            blob_db = SessionLocal()
            try:
                with blob_db.begin():
                    pending_blob_id = store_pending_blob(
                        blob_db,
                        user_id=kb["owner_id"],
                        kb_id=kb["id"],
                        source=blob_source,
                        original_name=file.filename or safe_name,
                        content=content,
                        content_type=getattr(file, "content_type", None),
                    )
            finally:
                blob_db.close()
            report["raw_blob_id"] = pending_blob_id
            temp_path.unlink(missing_ok=True)
        if require_review:
            versions = await run_in_threadpool(
                _stage_document_versions,
                kb["owner_id"],
                kb["id"],
                all_chunks,
                actor_id=user.id,
                change_note=change_note,
                report=report,
            )
            return {
                "filename": file.filename,
                "docs": docs_count,
                "chunks": len(all_chunks),
                "ingested": 0,
                "changed": 0,
                "unchanged": 0,
                "status": "pending_review",
                "versions": versions,
                "kb_id": kb["id"],
                "data_quality": report,
            }
        store = TenantAwareFactory.get_chroma_store_by_name(kb["collection_name"], cfg)

        def _replace() -> tuple[int, Dict[str, int]]:
            return _replace_changed_sources(
                store=store,
                user_id=kb["owner_id"],
                kb_id=kb["id"],
                chunks=all_chunks,
                report=report,
            )

        n, incremental = await run_in_threadpool(_replace)

        # P1：入库成功后失效答案/检索缓存，避免旧答案残留
        try:
            from api.deps import get_runtime_pipeline as _grp_sync
            _grp_sync(user_id=kb["owner_id"], kb=kb).invalidate_answer_cache()
        except Exception:
            pass

        _maybe_trigger_kg_build(
            kb["owner_id"],
            cfg,
            collection_name=kb["collection_name"],
            kb_id=kb["id"],
        )

        return {
            "filename": file.filename,
            "docs": docs_count,
            "chunks": len(all_chunks),
            "ingested": n,
            "changed": incremental["changed"],
            "unchanged": incremental["unchanged"],
            "status": "published",
            "versions": report.get("versions", []),
            "kb_id": kb["id"],
            "data_quality": report,
        }
    except HTTPException:
        if pending_blob_id:
            try:
                from src.raw_storage import discard_pending_blob

                discard_pending_blob(pending_blob_id)
            except Exception:
                pass
        raise
    except Exception as exc:
        if pending_blob_id:
            try:
                from src.raw_storage import discard_pending_blob

                discard_pending_blob(pending_blob_id)
            except Exception:
                pass
        logger.error("文件入库失败: %s", exc)
        raise HTTPException(status_code=500, detail=str(exc))
    finally:
        if staging_dir is not None:
            shutil.rmtree(staging_dir, ignore_errors=True)


@router.get("/api/v1/ingest/jobs", tags=["文档"])
def ingest_job_list(
    limit: int = Query(50, ge=1, le=200),
    status: Optional[str] = Query(None, pattern="^(queued|running|done|failed|interrupted)$"),
    current_user: User = Depends(get_current_user),
) -> Dict[str, Any]:
    """最近入库任务；客户端任务中心和 AX 共用这一份稳定快照。"""
    from src.ingest_jobs import list_jobs, stats

    jobs = [
        job
        for job in list_jobs(limit=limit, status=status)
        if not job.get("meta", {}).get("user_id")
        or job["meta"]["user_id"] == current_user.id
    ]
    return {"jobs": jobs, "total": len(jobs), **stats()}


@router.get("/api/v1/ingest/jobs/{job_id}", tags=["文档"])
def ingest_job_status(
    job_id: str,
    current_user: User = Depends(get_current_user),
) -> Dict[str, Any]:
    """查询异步入库任务状态（queued/running/done/failed + progress/stage/result）。

    P1 异步入库配套：``POST /api/v1/ingest?background=true`` 返回 job_id 后，
    前端轮询本接口拿进度，done 后 result 即同步入库同款返回体。
    """
    from src.ingest_jobs import get_job

    job = get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"任务不存在: {job_id}")
    owner_id = job.get("meta", {}).get("user_id")
    if owner_id and owner_id != current_user.id:
        raise HTTPException(status_code=404, detail=f"任务不存在: {job_id}")
    return job


class IngestURLBody(BaseModel):
    """网页入库请求。"""
    url: str = Field(..., min_length=4, description="网页地址（可省略协议，默认 https）")
    title: Optional[str] = Field(None, description="自定义标题，默认取网页 <title>")
    kb_id: Optional[str] = Field(None, description="目标知识库，缺省为默认知识库")
    background: bool = Field(False, description="true=异步入库，立即返回job_id")
    timeout: float = Field(15.0, ge=1.0, le=60.0, description="抓取超时（秒）")
    acl_template_id: Optional[str] = Field(None, max_length=36, description="知识库 ACL 模板")


class WebURLItem(BaseModel):
    """A selected public-web search result."""

    url: str = Field(..., min_length=4, max_length=2048)
    title: Optional[str] = Field(None, max_length=500)


class IngestURLsBody(BaseModel):
    """Batch import selected web resources."""

    urls: List[WebURLItem] = Field(..., min_length=1, max_length=20)
    kb_id: Optional[str] = None
    timeout: float = Field(30.0, ge=1.0, le=60.0)
    acl_template_id: Optional[str] = Field(None, max_length=36)


@router.post("/api/v1/ingest/url", tags=["文档"])
async def ingest_url(
    body: IngestURLBody,
    current_user: User = Depends(require_editor),
) -> Dict[str, Any]:
    """抓取网页正文并入库。需要认证。

    安全（SSRF 防护，实现见 ``src/web_loader.py``）：

    - 仅允许 http / https 协议；
    - **校验域名解析后的 IP**，拒绝内网 / 回环 / 链路本地 / 保留地址 ——
      只校验域名会被 DNS rebinding（``evil.com`` → ``127.0.0.1``）绕过；
    - 重定向**逐跳**复检，避免"公网地址 302 到内网"；
    - 限制响应体大小与 Content-Type，拒绝二进制。

    说明：以最终 URL 作为 ``source``，同一页面重复导入会覆盖旧分块而不是堆积。
    """
    user: User = current_user
    try:
        cfg = get_runtime_config()

        # P1 异步入库：URL抓取也可能慢，先返job_id，后台fetch→分块→upsert
        if body.background:
            from src.ingest_jobs import create_job, dispatch as _dispatch_job

            _kb_early = _resolve_kb(
                user,
                cfg,
                body.kb_id,
                required_role="editor",
                quota_scope="ingest",
            )
            _acl_policy = _resolve_ingest_acl_template(
                user, _kb_early["id"], body.acl_template_id
            )
            _uid, _kbid = _kb_early["owner_id"], _kb_early["id"]
            _cfg_snapshot = dict(cfg)
            _body_url, _body_title = body.url, body.title
            _body_timeout = body.timeout
            job_id = create_job(
                "url",
                _body_url,
                {
                    "kb_id": _kbid,
                    "kb_name": _kb_early.get("name", ""),
                    "collection_name": _kb_early["collection_name"],
                    "owner_id": _uid,
                    "url": _body_url,
                    "title": _body_title,
                    "timeout": _body_timeout,
                    "user_id": user.id,
                    "acl_template": _acl_policy,
                },
            )

            def _bg_url(reporter) -> Dict[str, Any]:
                from src.document_loader import Document as _Doc
                from src.web_search import fetch_page_for_ingest as _fetch2
                reporter(0.1, "fetch")
                _url_cfg = (_cfg_snapshot.get("document_loader") or {}).get("url") or {}
                page = _fetch2(
                    _cfg_snapshot, _body_url, timeout=_body_timeout,
                    max_bytes=int(_url_cfg.get("max_bytes", 5 * 1024 * 1024)),
                    allow_private=bool(_url_cfg.get("allow_private", False)),
                    max_chars=int(_url_cfg.get("max_chars", 200000)))
                title = (_body_title or page["title"] or page["url"]).strip()
                source = page["final_url"] or page["url"]
                docs = [_Doc(page=1, content=page["text"], metadata={
                    "source": source, "filepath": source, "filename": title,
                    "title": title, "ext": ".url", "url": page["url"],
                    "final_url": source,
                    "extractor": page.get("extractor", "builtin"),
                    "doc_status": "active",
                    "acl": _acl_policy["acl"] if _acl_policy else _cfg_snapshot.get("data_quality", {}).get("default_acl", "*")})]
                if _acl_policy:
                    apply_acl_template(docs, _acl_policy)
                reporter(0.4, "chunk")
                _split = get_splitter(_cfg_snapshot)
                chunks, rep = run_data_pipeline(
                    docs, _cfg_snapshot, _split,
                    decision_provider=_ingest_guard_provider(_cfg_snapshot))
                if _acl_policy:
                    apply_acl_template(chunks, _acl_policy)
                rep["docs"] = len(docs)
                if not chunks:
                    raise RuntimeError("网页正文为空，无法入库")
                for c in chunks:
                    c.metadata["kb_id"] = _kbid
                reporter(0.7, "upsert")
                _store = TenantAwareFactory.get_chroma_store_by_name(
                    _kb_early["collection_name"], _cfg_snapshot)
                n, incremental = _replace_changed_sources(
                    store=_store,
                    user_id=_uid,
                    kb_id=_kbid,
                    chunks=chunks,
                    report=rep,
                )
                try:
                    from api.deps import get_runtime_pipeline as _grp
                    _grp(user_id=_uid, kb=_kb_early).invalidate_answer_cache()
                except Exception:
                    pass
                _maybe_trigger_kg_build(
                    _uid,
                    _cfg_snapshot,
                    collection_name=_kb_early["collection_name"],
                    kb_id=_kbid,
                )
                return {"url": page["url"], "final_url": source, "title": title,
                        "chars": int(page["chars"]), "docs": len(docs),
                        "extractor": page.get("extractor", "builtin"),
                        "chunks": len(chunks), "ingested": n,
                        "changed": incremental["changed"],
                        "unchanged": incremental["unchanged"], "kb_id": _kbid}

            _dispatch_job(_bg_url, job_id)
            return {"job_id": job_id, "status": "queued", "url": body.url,
                    "kb_id": _kb_early["id"],
                    "poll": f"/api/v1/ingest/jobs/{job_id}"}

        url_cfg = (cfg.get("document_loader") or {}).get("url") or {}
        allow_private = bool(url_cfg.get("allow_private", False))
        kb = _resolve_kb(
            user,
            cfg,
            body.kb_id,
            required_role="editor",
            quota_scope="ingest",
        )
        acl_policy = _resolve_ingest_acl_template(user, kb["id"], body.acl_template_id)

        from src.document_loader import Document
        from src.web_loader import WebFetchError
        from src.web_search import fetch_page_for_ingest

        def _fetch() -> Dict[str, Any]:
            return fetch_page_for_ingest(
                cfg,
                body.url,
                timeout=body.timeout,
                max_bytes=int(url_cfg.get("max_bytes", 5 * 1024 * 1024)),
                allow_private=allow_private,
                max_chars=int(url_cfg.get("max_chars", 200000)),
            )

        try:
            page = await run_in_threadpool(_fetch)
        except WebFetchError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        title = (body.title or page["title"] or page["url"]).strip()
        source = page["final_url"] or page["url"]
        docs = [
            Document(
                page=1,
                content=page["text"],
                metadata={
                    "source": source,
                    "filepath": source,
                    "filename": title,
                    "title": title,
                    "ext": ".url",
                    "url": page["url"],
                    "final_url": source,
                    "extractor": page.get("extractor", "builtin"),
                    "doc_status": "active",
                    "acl": acl_policy["acl"] if acl_policy else cfg.get("data_quality", {}).get("default_acl", "*"),
                },
            )
        ]
        if acl_policy:
            apply_acl_template(docs, acl_policy)

        splitter = get_splitter(cfg)
        chunks, report = await run_in_threadpool(
            run_data_pipeline, docs, cfg, splitter, _ingest_guard_provider(cfg)
        )
        if acl_policy:
            apply_acl_template(chunks, acl_policy)
        report["docs"] = len(docs)
        if not chunks:
            gate = report.get("gate", {})
            if gate.get("rejected"):
                raise HTTPException(
                    status_code=422,
                    detail=f"内容未通过数据准入门：{gate.get('reasons', {})}",
                )
            raise HTTPException(status_code=400, detail="网页正文为空，无法入库")

        # 知识库隔离：写入目标知识库专属的 collection
        for c in chunks:
            c.metadata["kb_id"] = kb["id"]
        store = TenantAwareFactory.get_chroma_store_by_name(kb["collection_name"], cfg)

        def _replace() -> tuple[int, Dict[str, int]]:
            return _replace_changed_sources(
                store=store,
                user_id=kb["owner_id"],
                kb_id=kb["id"],
                chunks=chunks,
                report=report,
            )

        n, incremental = await run_in_threadpool(_replace)

        # P1：入库成功后失效答案/检索缓存，避免旧答案残留
        try:
            from api.deps import get_runtime_pipeline as _grp_url
            _grp_url(user_id=kb["owner_id"], kb=kb).invalidate_answer_cache()
        except Exception:
            pass

        _maybe_trigger_kg_build(
            kb["owner_id"],
            cfg,
            collection_name=kb["collection_name"],
            kb_id=kb["id"],
        )

        return {
            "url": page["url"],
            "final_url": source,
            "title": title,
            "chars": int(page["chars"]),
            "extractor": page.get("extractor", "builtin"),
            "docs": len(docs),
            "chunks": len(chunks),
            "ingested": n,
            "changed": incremental["changed"],
            "unchanged": incremental["unchanged"],
            "data_quality": report,
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("网页入库失败: %s", exc)
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/api/v1/ingest/urls", status_code=201, tags=["文档"])
@limiter.limit("20/minute")
async def ingest_urls(
    request: Request,
    body: IngestURLsBody,
    current_user: User = Depends(require_editor),
) -> Dict[str, Any]:
    """Queue 1-20 selected search results as independent URL ingest jobs."""
    del request
    from src.web_search import normalize_result_url

    seen = set()
    accepted: List[Dict[str, Any]] = []
    failures: List[Dict[str, Any]] = []
    for item in body.urls:
        normalized = normalize_result_url(item.url)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        try:
            queued = await ingest_url(
                IngestURLBody(
                    url=normalized,
                    title=item.title,
                    kb_id=body.kb_id,
                    background=True,
                    timeout=body.timeout,
                    acl_template_id=body.acl_template_id,
                ),
                current_user=current_user,
            )
            accepted.append(
                {
                    "url": normalized,
                    "title": item.title or "",
                    "job_id": queued.get("job_id"),
                    "status": queued.get("status", "queued"),
                    "poll": queued.get("poll"),
                    "kb_id": queued.get("kb_id"),
                }
            )
        except HTTPException as exc:
            failures.append({"url": normalized, "error": str(exc.detail)})
        except Exception as exc:  # noqa: BLE001 - keep the remaining selections usable
            logger.warning("批量网页任务提交失败 url=%s: %s", normalized, exc)
            failures.append({"url": normalized, "error": "提交入库任务失败"})

    if not accepted:
        detail = failures[0]["error"] if failures else "没有可导入的有效网址"
        raise HTTPException(status_code=503, detail=detail)
    return {
        "accepted": len(accepted),
        "failed": len(failures),
        "jobs": accepted,
        "failures": failures,
        "kb_id": accepted[0].get("kb_id") if accepted else body.kb_id,
    }


@router.post("/api/v1/ingest/dir", tags=["文档"])
async def ingest_directory(
    dir_path: str = Form(...),
    recursive: bool = Form(True),
    kb_id: Optional[str] = Form(None),
    background: bool = Form(False, description="true=异步入库，立即返回job_id"),
    acl_template_id: Optional[str] = Form(None, description="应用知识库内的文档 ACL 模板"),
    current_user: User = Depends(require_editor),
) -> Dict[str, Any]:
    """批量入库指定目录。需要认证。

    安全（P5 审计修复）：仅允许访问**当前用户自己的**上传子目录
    ``paths.raw_docs/<user.id[:8]>``。之前只校验到 ``data/raw`` 根，
    用户可以把其他用户上传的文件批量收进自己的知识库。
    """
    user: User = current_user
    try:
        cfg = get_runtime_config()
        kb = _resolve_kb(
            user,
            cfg,
            kb_id,
            required_role="editor",
            quota_scope="ingest",
        )
        acl_policy = _resolve_ingest_acl_template(user, kb["id"], acl_template_id)

        raw_root = resolve_path(cfg.get("paths", {}).get("raw_docs", "data/raw"))
        user_scope = raw_root / user.id[:8]
        target = resolve_path(dir_path)
        if not target.exists():
            raise HTTPException(status_code=404, detail=f"目录不存在: {dir_path}")
        _ensure_within(user_scope, target)

        # P1 异步入库：目录批量同样支持 background=true
        if background:
            from src.ingest_jobs import create_job, dispatch as _dispatch_job

            _kb_e, _uid, _cfg_s = kb, kb["owner_id"], dict(cfg)
            _tgt, _rec = str(target), bool(recursive)
            job_id = create_job(
                "dir",
                _tgt,
                {
                    "kb_id": _kb_e["id"],
                    "kb_name": _kb_e.get("name", ""),
                    "collection_name": _kb_e["collection_name"],
                    "owner_id": _uid,
                    "dir": _tgt,
                    "recursive": _rec,
                    "user_id": user.id,
                    "acl_template": acl_policy,
                },
            )

            def _bg_dir(reporter) -> Dict[str, Any]:
                reporter(0.1, "parse")
                _split = get_splitter(_cfg_s)
                _dl_cfg = _cfg_s.get("document_loader", {}) or {}
                docs = enrich_directory(
                    _tgt,
                    default_acl=(
                        acl_policy["acl"]
                        if acl_policy
                        else _cfg_s.get("data_quality", {}).get("default_acl", "*")
                    ),
                    recursive=_rec,
                    ocr_cfg=_dl_cfg.get("ocr") or {},
                    xiaomi_cfg=_dl_cfg.get("xiaomi") or {},
                    vision_cfg=_dl_cfg.get("vision") or {},
                )
                if acl_policy:
                    apply_acl_template(docs, acl_policy)
                if not docs:
                    docs = load_directory(
                        _tgt,
                        pdf_engine=_dl_cfg.get("pdf_engine", "pdfplumber"),
                        recursive=_rec,
                        ocr_cfg=_dl_cfg.get("ocr") or {},
                        xiaomi_cfg=_dl_cfg.get("xiaomi") or {},
                        vision_cfg=_dl_cfg.get("vision") or {},
                        encoding=_dl_cfg.get("encoding", "utf-8"))
                chunks, rep = run_data_pipeline(
                    docs, _cfg_s, _split,
                    decision_provider=_ingest_guard_provider(_cfg_s))
                if acl_policy:
                    apply_acl_template(chunks, acl_policy)
                for ch in chunks:
                    ch.metadata["kb_id"] = _kb_e["id"]
                rep["docs"] = len(docs)
                if not chunks:
                    raise RuntimeError("目录中没有可入库内容")
                reporter(0.6, "upsert")
                _store = TenantAwareFactory.get_chroma_store_by_name(
                    _kb_e["collection_name"], _cfg_s)
                n, incremental = _replace_changed_sources(
                    store=_store,
                    user_id=_uid,
                    kb_id=_kb_e["id"],
                    chunks=chunks,
                    report=rep,
                )
                try:
                    from api.deps import get_runtime_pipeline as _grp2
                    _grp2(user_id=_uid, kb=_kb_e).invalidate_answer_cache()
                except Exception:
                    pass
                _maybe_trigger_kg_build(
                    _uid,
                    _cfg_s,
                    collection_name=_kb_e["collection_name"],
                    kb_id=_kb_e["id"],
                )
                return {"dir": _tgt, "docs": len(docs), "chunks": len(chunks),
                        "ingested": n, "changed": incremental["changed"],
                        "unchanged": incremental["unchanged"], "kb_id": _kb_e["id"]}

            _dispatch_job(_bg_dir, job_id)
            return {"job_id": job_id, "status": "queued", "dir": str(target),
                    "kb_id": kb["id"], "poll": f"/api/v1/ingest/jobs/{job_id}"}

        splitter = get_splitter(cfg)

        def _parse_and_chunk() -> tuple:
            """与单文件入库相同的数据层管线（元数据增强 → 清洗 → 去重 → 准入 → 分块）。"""
            _dl_cfg = cfg.get("document_loader", {}) or {}
            docs = enrich_directory(
                target,
                default_acl=cfg.get("data_quality", {}).get("default_acl", "*"),
                recursive=recursive,
                ocr_cfg=_dl_cfg.get("ocr") or {},
                xiaomi_cfg=_dl_cfg.get("xiaomi") or {},
                vision_cfg=_dl_cfg.get("vision") or {},
            )
            if not docs:
                docs = load_directory(
                    target,
                    pdf_engine=_dl_cfg.get("pdf_engine", "pdfplumber"),
                    recursive=recursive,
                    ocr_cfg=_dl_cfg.get("ocr") or {},
                    xiaomi_cfg=_dl_cfg.get("xiaomi") or {},
                    vision_cfg=_dl_cfg.get("vision") or {},
                    encoding=_dl_cfg.get("encoding", "utf-8"),
                )
            chunks, report = run_data_pipeline(
                docs, cfg, splitter, decision_provider=_ingest_guard_provider(cfg)
            )
            for chunk in chunks:
                chunk.metadata["kb_id"] = kb["id"]
            report["docs"] = len(docs)
            return len(docs), chunks, report

        docs_count, all_chunks, report = await run_in_threadpool(_parse_and_chunk)
        if not all_chunks:
            gate = report.get("gate", {})
            if gate.get("rejected"):
                raise HTTPException(
                    status_code=422,
                    detail=f"内容未通过数据准入门：{gate.get('reasons', {})} {gate.get('details', [])[:5]}",
                )
            raise HTTPException(status_code=400, detail="目录中没有可入库内容")

        store = TenantAwareFactory.get_chroma_store_by_name(kb["collection_name"], cfg)
        def _replace() -> tuple[int, Dict[str, int]]:
            return _replace_changed_sources(
                store=store,
                user_id=kb["owner_id"],
                kb_id=kb["id"],
                chunks=all_chunks,
                report=report,
            )

        n, incremental = await run_in_threadpool(_replace)

        # P1：入库成功后失效答案/检索缓存，避免旧答案残留
        try:
            from api.deps import get_runtime_pipeline as _grp_dir
            _grp_dir(user_id=kb["owner_id"], kb=kb).invalidate_answer_cache()
        except Exception:
            pass

        _maybe_trigger_kg_build(
            kb["owner_id"],
            cfg,
            collection_name=kb["collection_name"],
            kb_id=kb["id"],
        )

        return {
            "dir": str(target),
            "docs": docs_count,
            "chunks": len(all_chunks),
            "ingested": n,
            "changed": incremental["changed"],
            "unchanged": incremental["unchanged"],
            "kb_id": kb["id"],
            "data_quality": report,
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("目录入库失败: %s", exc)
        raise HTTPException(status_code=500, detail=str(exc))


# =========================== WebSocket Chat ===========================
@router.websocket("/ws/chat")
async def websocket_chat(websocket: WebSocket):
    """WebSocket 流式问答。

    服务不需要登录：连接建立后直接绑定本地用户（见 :mod:`src.middleware.identity`）。

    P1.3：通过 ``LLMConcurrencyGate.semaphore`` 限制并发 LLM 调用，避免
    单实例下被并发 WS 流量击穿。
    """
    db = SessionLocal()
    try:
        from src.team_auth import websocket_user

        try:
            ws_user = websocket_user(websocket, db)
        except PermissionError as auth_exc:
            await websocket.close(code=1008, reason=str(auth_exc))
            return
        user_id = ws_user.id
        await websocket.accept()
        connection_state = {"connected": True}

        async def _safe_send(payload: Dict[str, Any]) -> bool:
            """Send only while the peer is connected; close errors are terminal."""
            if not connection_state["connected"]:
                return False
            try:
                await websocket.send_json(payload)
                return True
            except Exception as exc:  # noqa: BLE001 - filtered below
                if not _is_websocket_disconnect_error(exc):
                    raise
                connection_state["connected"] = False
                logger.info("WebSocket 客户端已断开，停止发送: %s", type(exc).__name__)
                return False

        while True:
            data = await websocket.receive_json()
            request_id = str(data.get("request_id") or uuid.uuid4().hex)

            def _with_request_id(event: Dict[str, Any]) -> Dict[str, Any]:
                return {**event, "request_id": request_id}

            query = data.get("query", "")
            # 缺省回落：前端不传 top_k 时用配置里的 retrieval.top_k。
            # 此前写死 4，配置的 top_k 对 WebSocket 完全失效。
            _cfg_ws = get_runtime_config()
            top_k = data.get("top_k") or int(
                (_cfg_ws.get("retrieval", {}) or {}).get("top_k", 8) or 8
            )
            session_id = str(data.get("session_id") or "default")
            kb_id = data.get("kb_id")
            direct = data.get("direct", False)

            if not query:
                if not await _safe_send(
                    _with_request_id({"event": "error", "data": "query is required"})
                ):
                    return
                continue

            started = time.perf_counter()

            # 指定知识库时在该库内检索（与 /api/v1/chat 行为一致）
            try:
                kb = _resolve_kb(
                    ws_user,
                    _cfg_ws,
                    kb_id,
                    quota_scope="chat",
                )
            except HTTPException as kb_exc:
                if not await _safe_send(
                    _with_request_id({"event": "error", "data": str(kb_exc.detail)})
                ):
                    return
                continue

            # 长期记忆：显式"记住"指令先行落库（失败/替身缺失均不影响问答）
            try:
                pipeline_probe: RAGPipeline = get_runtime_pipeline(
                    user_id=(kb or {}).get("owner_id") or user_id, kb=kb
                )
                lt_probe = getattr(pipeline_probe, "long_term_store", None)
                if lt_probe is not None:
                    lt_probe.maybe_remember_from_message(user_id, query)
            except Exception as exc:  # noqa: BLE001
                logger.warning("WS 长期记忆写入失败（已忽略）: %s", exc)

            history = _load_session_history(db, user_id, session_id)
            answer_buf = {"text": ""}
            metadata_buf = {"sources": [], "verification": None, "timings": {}}
            cancel_requested = {"value": False}

            async def _watch_cancel() -> None:
                """同一连接上等待取消消息；request_id 为空时取消当前请求。"""
                try:
                    while True:
                        incoming = await websocket.receive_json()
                        action = incoming.get("event") or incoming.get("type")
                        incoming_id = incoming.get("request_id")
                        if action in {"cancel", "stop"} and (
                            not incoming_id or str(incoming_id) == request_id
                        ):
                            cancel_requested["value"] = True
                            return
                except (WebSocketDisconnect, RuntimeError):
                    connection_state["connected"] = False
                    return

            # P1-4：记录时机，用于流式响应的性能元数据
            retrieval_start = time.perf_counter()
            ttft_ms: Optional[float] = None
            first_token_time: Optional[float] = None

            # LLMConcurrencyGate 由模型提供方在真正调用模型时持有。这里不能
            # 再包一层同一把进程内闸：并发 WebSocket 占满外层许可后，内层
            # 模型调用会等待自己已经持有的许可，形成嵌套获取/死锁。
            async def _run() -> bool:
                nonlocal ttft_ms, first_token_time
                pipeline: RAGPipeline = get_runtime_pipeline(
                    user_id=(kb or {}).get("owner_id") or user_id, kb=kb
                )
                watcher = asyncio.create_task(_watch_cancel())
                stream = pipeline.astream_answer(
                    query,
                    top_k=top_k,
                    history=history,
                    user_id=user_id,
                    allowed_groups=_allowed_groups(ws_user),
                    direct=direct,
                )
                try:
                    async for event in stream:
                        if cancel_requested["value"]:
                            break
                        event_type = event.get("event")

                        # P1-4 修复：收集流式元数据
                        if event_type == "hits":
                            metadata_buf["sources"] = event.get("data", [])
                            metadata_buf["timings"]["retrieval_ms"] = round(
                                (time.perf_counter() - retrieval_start) * 1000, 2
                            )
                        elif event_type == "token":
                            if first_token_time is None:
                                first_token_time = time.perf_counter()
                                ttft_ms = round((first_token_time - started) * 1000, 2)
                                metadata_buf["timings"]["ttft_ms"] = ttft_ms
                            answer_buf["text"] += str(event.get("data") or "")
                        elif event_type == "replace":
                            # 生成后校验发现硬事实或引用缺陷时，服务端会以拒答
                            # 文案撤回整轮可见答案；持久化也必须保存替换后的文本。
                            answer_buf["text"] = str(event.get("data") or "")
                            metadata_buf["sources"] = []
                            metadata_buf["verification"] = event.get("verification")
                        elif event_type == "done":
                            metadata_buf["sources"] = event.get("data", [])
                            metadata_buf["verification"] = event.get("verification")
                            # 计算生成总时长
                            if first_token_time:
                                metadata_buf["timings"]["generation_ms"] = round(
                                    (time.perf_counter() - first_token_time) * 1000, 2
                                )

                        if not await _safe_send(_with_request_id(event)):
                            cancel_requested["value"] = True
                            break
                finally:
                    close_stream = getattr(stream, "aclose", None)
                    if callable(close_stream):
                        try:
                            await close_stream()
                        except (asyncio.CancelledError, WebSocketDisconnect, RuntimeError):
                            pass
                    watcher.cancel()
                    try:
                        await watcher
                    except (asyncio.CancelledError, WebSocketDisconnect, RuntimeError):
                        pass

                if cancel_requested["value"]:
                    return True
                
                # P1-4：流式结束后发送汇总元数据事件
                total_ms = round((time.perf_counter() - started) * 1000, 2)
                metadata_buf["timings"]["total_ms"] = total_ms
                conflicts = []
                if not direct:
                    try:
                        conflicts = await asyncio.to_thread(
                            _detect_answer_conflicts,
                            pipeline,
                            query,
                            ws_user,
                            kb,
                            [],
                            _cfg_ws,
                        )
                    except Exception as conflict_exc:  # noqa: BLE001
                        logger.info("流式问答冲突扫描失败（已忽略）: %s", conflict_exc)
                if conflicts:
                    metadata_buf["verification"] = {
                        **(metadata_buf.get("verification") or {}),
                        "conflicts": conflicts,
                    }
                
                await _safe_send({
                    "event": "metadata",
                    "data": {
                        "sources": metadata_buf["sources"],
                        "verification": metadata_buf["verification"],
                        "timings": metadata_buf["timings"],
                        "conflicts": conflicts,
                    },
                    "request_id": request_id,
                })
                return False if connection_state["connected"] else True

            try:
                was_cancelled = await _run()
                # 回写即时记忆
                SESSION_MEMORY.append(user_id, session_id, "user", query)
                SESSION_MEMORY.append(user_id, session_id, "assistant", answer_buf["text"])

                # 会话持久化：session_id 指向真实会话时落库（与 /api/v1/chat 对齐）
                if session_id and session_id != "default" and answer_buf["text"]:
                    try:
                        from src.kb_service import KBError, append_message

                        append_message(db, user_id, session_id, "user", query)
                        append_message(
                            db,
                            user_id,
                            session_id,
                            "assistant",
                            answer_buf["text"],
                            metadata_buf["sources"],
                            verification=metadata_buf["verification"],
                            timings=metadata_buf["timings"],
                        )
                    except KBError:
                        pass
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("WS 会话消息落库失败（已忽略）: %s", exc)
                verification = metadata_buf.get("verification") or {}
                if isinstance(verification, dict) and verification.get("refused"):
                    _record_knowledge_gap(
                        db,
                        ws_user,
                        query=query,
                        answer=answer_buf["text"],
                        kb_id=(kb or {}).get("id"),
                        session_id=session_id if session_id != "default" else None,
                        reason="refused",
                        detail=str(verification.get("status") or ""),
                    )
                if was_cancelled:
                    await _safe_send(
                        _with_request_id({
                            "event": "cancelled",
                            "data": metadata_buf["sources"],
                        })
                    )
            except Exception as exc:
                if _is_websocket_disconnect_error(exc):
                    logger.info("WebSocket 客户端断开，流式生成已停止")
                    connection_state["connected"] = False
                    return
                code = _generation_failure_code(exc)
                logger.error(
                    "WebSocket 流式生成失败: error_type=%s, code=%s",
                    type(exc).__name__,
                    code,
                )
                if code == "internal_error":
                    message = "问答处理失败，请稍后重试"
                elif code == "generation_capacity_exhausted":
                    message = "生成服务当前繁忙，请稍后重试"
                elif code == "generation_circuit_open":
                    message = "生成模型暂时不可用，请稍后重试或切换摘录模式"
                else:
                    message = "生成依赖暂时不可用，请稍后重试或切换摘录模式"
                if not await _safe_send(
                    _with_request_id(
                        {
                            "event": "error",
                            "data": message,
                            "code": code,
                        }
                    )
                ):
                    return
                # 错误后必须补一条 done：客户端普遍以 "done" 作为"本轮结束"的
                # 信号，只发 error 就结束会让前端一直转圈 / 测试 receive_json 永久阻塞。
                try:
                    await _safe_send({
                        "event": "done",
                        "data": metadata_buf["sources"],
                        "verification": metadata_buf["verification"],
                        "request_id": request_id,
                    })
                except Exception:  # noqa: BLE001 - 连接可能已断开
                    pass
    except WebSocketDisconnect:
        logger.info("WebSocket 客户端断开")
    except Exception as exc:
        if _is_websocket_disconnect_error(exc):
            logger.info("WebSocket 客户端断开: %s", type(exc).__name__)
            return
        # 顶层异常（如 get_local_user 失败、DB 不可用）必须回一条 error 事件。
        # 此前只写日志就静默结束，客户端那边 receive_json() 会一直等下去 ——
        # 前端表现为"消息一直转圈"，服务端日志里也只有一行 ERROR，极难定位。
        logger.error(
            "WebSocket 异常: error_type=%s, code=%s",
            type(exc).__name__,
            _generation_failure_code(exc),
        )
        try:
            # ``_safe_send`` only exists after accept; this fallback is for
            # pre-accept/local initialization failures.
            await websocket.send_json(
                {
                    "event": "error",
                    "data": "会话初始化失败，请稍后重试",
                    "code": "session_initialization_failed",
                }
            )
        except Exception as send_exc:  # noqa: BLE001
            if not _is_websocket_disconnect_error(send_exc):
                logger.exception("WebSocket 错误提示发送失败")
    finally:
        db.close()
