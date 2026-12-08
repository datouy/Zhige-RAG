"""Pure request helpers shared by chat route modules."""
from __future__ import annotations

import hashlib
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import (
    HTTPException,
    UploadFile,
    WebSocketDisconnect,
)
from sqlalchemy.orm import Session

from api.deps import (
    get_decision_provider,
)
from src.bounded_executor import WorkPoolBackpressureError
from src.db.database import SessionLocal
from src.db.models import (
    DocumentAsset,
    DocumentRecord,
    DocumentTable,
    KnowledgeGap,
    User,
)
from src.circuit_breaker import CircuitBreakerOpenError
from src.http_client import RemoteServiceError
from src.llm_concurrency import (
    LLMConcurrencyLimitError,
    LLMConcurrencyTimeoutError,
)
from src.memory import SESSION_MEMORY
from src.rag_pipeline import RAGPipeline
from src.retrieval_utils import RetrievalUnavailableError
from src.raw_storage import (
    merge_raw_storage_history,
    stream_to_path,
)
from src.utils import SUPPORTED_EXTENSIONS, get_logger

logger = get_logger("api.routes.chat_support")


def _session_factory():
    """Resolve the legacy facade override before the support-module default."""
    try:
        import api.routes.chat as chat_routes

        return getattr(chat_routes, "SessionLocal", SessionLocal)
    except Exception:
        return SessionLocal


_GENERATION_UNAVAILABLE_ERRORS = (
    RetrievalUnavailableError,
    TimeoutError,
    RemoteServiceError,
    CircuitBreakerOpenError,
    LLMConcurrencyLimitError,
    LLMConcurrencyTimeoutError,
    WorkPoolBackpressureError,
)


def _generation_failure_code(exc: BaseException) -> str:
    """Return a stable, non-sensitive code for audit and UI troubleshooting."""
    if isinstance(exc, RetrievalUnavailableError):
        return "retrieval_backend_unavailable"
    if isinstance(exc, CircuitBreakerOpenError):
        return "generation_circuit_open"
    if isinstance(exc, (LLMConcurrencyLimitError, WorkPoolBackpressureError)):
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
    if isinstance(exc, (LLMConcurrencyLimitError, WorkPoolBackpressureError)):
        retry_after = "5"
    elif isinstance(exc, CircuitBreakerOpenError):
        retry_after = str(max(1, min(60, int(exc.remaining_timeout) + 1)))
    elif isinstance(exc, LLMConcurrencyTimeoutError):
        retry_after = "15"

    messages = {
        "retrieval_backend_unavailable": "检索服务暂时不可用，请稍后重试",
        "generation_capacity_exhausted": "检索或生成服务当前繁忙，请稍后重试",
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


def _ingest_queue_failure_http(exc: BaseException) -> Optional[HTTPException]:
    """Map durable-queue saturation to a retryable HTTP response."""
    from src.ingest_jobs import IngestQueueFullError

    if not isinstance(exc, IngestQueueFullError):
        return None
    return HTTPException(
        status_code=429,
        detail=str(exc),
        headers={
            "Retry-After": "5",
            "X-Zhige-Error-Code": "ingest_capacity_exhausted",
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


def _federated_concurrency_limit() -> int:
    """Bound simultaneous vector-store calls for a federated search."""
    try:
        value = int(os.getenv("FEDERATED_SEARCH_CONCURRENCY", "8") or 8)
    except (TypeError, ValueError):
        value = 8
    return max(1, min(32, value))


def _raise_if_federated_backend_is_unavailable(
    kb_payloads: List[Dict[str, Any]],
    successful_lists: List[List[Any]],
) -> None:
    """Reject an all-backend outage instead of returning a misleading empty result."""
    if kb_payloads and not successful_lists:
        raise RetrievalUnavailableError("联合检索后端暂时不可用")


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
    return stream_to_path(file, dest, max_bytes)


def _apply_storage_source(
    docs: List[Any], source_name: str, storage_key: str
) -> None:
    """Keep the user-visible source stable while parsing from a staging path."""
    for doc in docs:
        doc.metadata = dict(doc.metadata or {})
        doc.metadata["source"] = source_name
        doc.metadata["filepath"] = f"raw://{storage_key}"


def _check_extension(filename: str) -> str:
    """校验扩展名在白名单内（写盘之前拒绝，避免垃圾文件落盘）。"""
    ext = Path(filename).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的文件类型 {ext}，仅支持：{sorted(SUPPORTED_EXTENSIONS)}",
        )
    return ext


def _parse_datetime_safe(raw: Any) -> Optional[Any]:
    """把 metadata 中的 updated_at 字符串转回 datetime（解析失败返回 None）。"""
    from datetime import datetime as _dt

    value = str(raw or "").strip()
    if not value:
        return None
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d",
        "%Y/%m/%d",
        "%Y.%m.%d",
    ):
        try:
            return _dt.strptime(value, fmt)
        except (ValueError, TypeError):
            continue
    try:
        return _dt.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)
    except (ValueError, TypeError):
        return None


def _register_documents(
    db: Session, user_id: str, chunks: List[Any], report: Dict[str, Any]
) -> Dict[str, DocumentRecord]:
    """数据层登记：把本次入库结果写入 document_records 台账（按 source upsert）。

    台账是"来源明确"的可审计依据：来源文件名、标题、状态、权限、内容哈希、
    分块数、源文件更新时间。与向量库 metadata 一一对应。
    """
    if not chunks:
        return {}

    grouped: Dict[tuple[str, Optional[str]], List[Any]] = {}
    for chunk in chunks:
        metadata = dict(chunk.metadata or {})
        source = str(metadata.get("source") or metadata.get("filepath") or "unknown")
        grouped.setdefault((source, metadata.get("kb_id")), []).append(chunk)

    report_hashes = report.get("content_hashes") or []
    records: Dict[str, DocumentRecord] = {}
    for index, ((source, kb_id), source_chunks) in enumerate(grouped.items()):
        metadata = dict(source_chunks[0].metadata or {})
        filepath = str(metadata.get("filepath") or "")
        raw_storage_key = (
            filepath.removeprefix("raw://")
            if filepath.startswith("raw://") and len(filepath) > len("raw://")
            else None
        )
        content = "\n".join(str(chunk.text or "") for chunk in source_chunks)
        content_hash = (
            hashlib.sha256(content.encode("utf-8")).hexdigest()
            if content
            else (report_hashes[index] if index < len(report_hashes) else None)
        )
        values = {
            "kb_id": kb_id,
            "title": metadata.get("title") or source,
            "doc_status": str(metadata.get("doc_status") or "active"),
            "acl": str(metadata.get("acl") or "*"),
            "department": str(metadata.get("department") or "") or None,
            "chunk_count": len(source_chunks),
            "file_ext": metadata.get("ext"),
            "raw_storage_key": raw_storage_key,
            "content_hash": content_hash,
            "updated_at_source": _parse_datetime_safe(metadata.get("updated_at")),
            "index_status": "indexed",
            "last_indexed_at": datetime.utcnow(),
            "last_index_error": None,
        }
        governance_values: Dict[str, Any] = {}
        explicit_governance = {
            item.strip()
            for item in str(metadata.get("governance_source_fields") or "").split(",")
            if item.strip()
        }
        if "responsible_user_id" in explicit_governance:
            governance_values["responsible_user_id"] = str(metadata["responsible_user_id"]).strip()
        if "responsible_name" in explicit_governance:
            governance_values["responsible_name"] = str(metadata["responsible_name"]).strip()
        if "review_interval_days" in explicit_governance:
            try:
                governance_values["review_interval_days"] = max(
                    1, int(metadata["review_interval_days"])
                )
            except (TypeError, ValueError):
                pass
        for field_name in ("effective_at", "valid_until", "last_reviewed_at"):
            if field_name in explicit_governance:
                parsed = _parse_datetime_safe(metadata.get(field_name))
                governance_values[field_name] = parsed
        query = db.query(DocumentRecord).filter(
            DocumentRecord.user_id == user_id,
            DocumentRecord.source == source,
        )
        query = (
            query.filter(DocumentRecord.kb_id == kb_id)
            if kb_id is not None
            else query.filter(DocumentRecord.kb_id.is_(None))
        )
        record = query.first()
        if record is None:
            record = DocumentRecord(
                user_id=user_id,
                source=source,
                superseded_raw_storage_keys_json="[]",
                **values,
                **governance_values,
            )
            db.add(record)
        else:
            values["superseded_raw_storage_keys_json"] = merge_raw_storage_history(
                record.superseded_raw_storage_keys_json,
                record.raw_storage_key,
                raw_storage_key,
            )
            for key, value in {**values, **governance_values}.items():
                setattr(record, key, value)
        records[source] = record
    db.flush()
    _sync_document_assets(db, records, chunks, report)
    return records


def _sync_document_assets(
    db: Session,
    records: Dict[str, DocumentRecord],
    chunks: List[Any],
    report: Dict[str, Any],
) -> None:
    """Persist structured tables and image descriptions used by rich citations."""
    import json as _json

    table_assets_present = "table_assets" in report
    table_assets = (report.get("table_assets") or []) if table_assets_present else []
    table_sources = {
        str(asset.get("source") or "")
        for asset in table_assets
        if asset.get("source")
    }
    for source in (set(records) | table_sources) if table_assets_present else set():
        record = records.get(source)
        if record is None:
            continue
        existing = {
            row.table_id: row
            for row in db.query(DocumentTable)
            .filter(DocumentTable.document_id == record.id)
            .all()
        }
        active_ids: set[str] = set()
        for asset in table_assets:
            if str(asset.get("source") or "") != source:
                continue
            table_id = str(asset.get("table_id") or "")
            if not table_id:
                continue
            active_ids.add(table_id)
            row = existing.get(table_id)
            if row is None:
                row = DocumentTable(
                    user_id=record.user_id,
                    kb_id=str(record.kb_id or ""),
                    document_id=record.id,
                    source=record.source,
                    table_id=table_id,
                )
                db.add(row)
            row.sheet_name = str(asset.get("sheet_name") or "") or None
            row.table_index = int(asset.get("table_index") or 0)
            row.headers_json = _json.dumps(asset.get("headers") or [], ensure_ascii=False)
            row.rows_json = _json.dumps(asset.get("rows") or [], ensure_ascii=False)
            row.bbox_json = _json.dumps(asset.get("bbox") or None, ensure_ascii=False)
        for table_id, row in existing.items():
            if table_id not in active_ids:
                db.delete(row)
    db.flush()

    # Asset chunks are separate documents, so their metadata is authoritative.
    image_rows: Dict[str, Dict[str, Any]] = {}
    for chunk in chunks:
        metadata = dict(chunk.metadata or {})
        if str(metadata.get("content_type") or "") != "image":
            continue
        asset_key = str(metadata.get("asset_id") or "")
        if not asset_key:
            continue
        image_rows[asset_key] = metadata
    for asset_key, metadata in image_rows.items():
        source = str(metadata.get("source") or "")
        record = records.get(source)
        if record is None:
            continue
        row = (
            db.query(DocumentAsset)
            .filter(
                DocumentAsset.document_id == record.id,
                DocumentAsset.asset_key == asset_key,
            )
            .first()
        )
        if row is None:
            row = DocumentAsset(
                user_id=record.user_id,
                kb_id=str(record.kb_id or ""),
                document_id=record.id,
                source=record.source,
                asset_key=asset_key,
            )
            db.add(row)
        row.asset_type = "image"
        row.page = int(metadata.get("page") or 1)
        row.asset_index = int(metadata.get("asset_index") or 0)
        row.bbox_json = str(metadata.get("page_bbox") or "") or None
        row.caption = str(metadata.get("vision_caption") or "")
        row.metadata_json = _json.dumps(
            {
                "vision_model": metadata.get("vision_model"),
                "ocr": metadata.get("ocr"),
            },
            ensure_ascii=False,
        )
    db.flush()


def _commit_ingestion_metadata(
    user_id: str,
    chunks: List[Any],
    report: Dict[str, Any],
    kb_id: str,
) -> None:
    """在向量事务回调中一次性提交台账与知识库统计。"""
    from src.kb_service import refresh_kb_stats

    db = _session_factory()()
    try:
        records = _register_documents(db, user_id, chunks, report)
        if report.get("snapshot_version", True):
            from src.version_service import create_version_snapshot, version_summary

            actor_id = str(report.get("actor_id") or user_id)
            change_note = str(report.get("change_note") or "文档内容更新")
            grouped = _group_chunks_by_source(chunks)
            version_rows: List[Dict[str, Any]] = []
            for source, source_chunks in grouped.items():
                record = records.get(source)
                if record is None:
                    continue
                try:
                    with db.begin_nested():
                        source_tables = [
                            asset
                            for asset in (report.get("table_assets") or [])
                            if str(asset.get("source") or "") == source
                        ]
                        source_images = [
                            {
                                "asset_id": chunk.metadata.get("asset_id"),
                                "page": chunk.metadata.get("page"),
                                "asset_index": chunk.metadata.get("asset_index"),
                                "page_bbox": chunk.metadata.get("page_bbox"),
                                "caption": chunk.metadata.get("vision_caption"),
                                "metadata": chunk.metadata,
                            }
                            for chunk in source_chunks
                            if str((chunk.metadata or {}).get("content_type") or "") == "image"
                            and (chunk.metadata or {}).get("asset_id")
                        ]
                        version, _created = create_version_snapshot(
                            db,
                            record=record,
                            chunks=source_chunks,
                            actor_id=actor_id,
                            change_note=change_note,
                            status="published",
                            sidecar={"tables": source_tables, "images": source_images},
                        )
                        version_rows.append(version_summary(version))
                except Exception as version_exc:  # noqa: BLE001 - indexing remains usable
                    logger.warning("文档版本快照写入失败（不影响索引）: %s", version_exc)
            report["versions"] = version_rows
        refresh_kb_stats(db, user_id, kb_id, commit=False)
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _stage_document_versions(
    user_id: str,
    kb_id: str,
    chunks: List[Any],
    *,
    actor_id: str,
    change_note: str = "",
    report: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Persist review-gated snapshots without changing searchable vectors."""
    from src.version_service import create_version_snapshot, version_summary

    grouped = _group_chunks_by_source(chunks)
    db = _session_factory()()
    staged: List[Dict[str, Any]] = []
    try:
        for source, source_chunks in grouped.items():
            metadata = dict(source_chunks[0].metadata or {}) if source_chunks else {}
            record = (
                db.query(DocumentRecord)
                .filter(
                    DocumentRecord.user_id == user_id,
                    DocumentRecord.kb_id == kb_id,
                    DocumentRecord.source == source,
                )
                .first()
            )
            if record is None:
                record = DocumentRecord(
                    user_id=user_id,
                    kb_id=kb_id,
                    source=source,
                    title=metadata.get("title") or source,
                    doc_status=str(metadata.get("doc_status") or "draft"),
                    acl=str(metadata.get("acl") or "*"),
                    department=str(metadata.get("department") or "") or None,
                    chunk_count=0,
                    file_ext=metadata.get("ext"),
                    index_status="pending_review",
                    last_index_error=None,
                    review_interval_days=max(
                        1, int(metadata.get("review_interval_days") or 90)
                    ),
                    valid_until=_parse_datetime_safe(metadata.get("valid_until")),
                    effective_at=_parse_datetime_safe(metadata.get("effective_at")),
                )
                db.add(record)
                db.flush()
            version, _created = create_version_snapshot(
                db,
                record=record,
                chunks=source_chunks,
                actor_id=actor_id,
                change_note=change_note,
                status="pending_review",
                sidecar={
                    "tables": [
                        asset
                        for asset in ((report or {}).get("table_assets") or [])
                        if str(asset.get("source") or "") == source
                    ],
                    "images": [
                        {
                            "asset_id": chunk.metadata.get("asset_id"),
                            "page": chunk.metadata.get("page"),
                            "asset_index": chunk.metadata.get("asset_index"),
                            "page_bbox": chunk.metadata.get("page_bbox"),
                            "caption": chunk.metadata.get("vision_caption"),
                            "metadata": chunk.metadata,
                        }
                        for chunk in source_chunks
                        if str((chunk.metadata or {}).get("content_type") or "") == "image"
                        and (chunk.metadata or {}).get("asset_id")
                    ],
                },
            )
            staged.append(version_summary(version))
        db.commit()
        return staged
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _group_chunks_by_source(chunks: List[Any]) -> Dict[str, List[Any]]:
    grouped: Dict[str, List[Any]] = {}
    for chunk in chunks:
        metadata = dict(chunk.metadata or {})
        source = str(metadata.get("source") or metadata.get("filepath") or "unknown")
        grouped.setdefault(source, []).append(chunk)
    return grouped


def _source_content_hash(source_chunks: List[Any]) -> str:
    content = "\n".join(str(chunk.text or "") for chunk in source_chunks)
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _partition_changed_sources(
    user_id: str,
    kb_id: str,
    chunks: List[Any],
) -> tuple[List[Any], List[str], Dict[str, int]]:
    """按来源比较现有 content_hash；读取失败时保守地全量重建。"""
    grouped = _group_chunks_by_source(chunks)
    if not grouped:
        return [], [], {"scanned": 0, "changed": 0, "unchanged": 0}

    sources = sorted(grouped)
    db = _session_factory()()
    try:
        records = (
            db.query(DocumentRecord.source, DocumentRecord.content_hash)
            .filter(
                DocumentRecord.user_id == user_id,
                DocumentRecord.kb_id == kb_id,
                DocumentRecord.source.in_(sources),
            )
            .all()
        )
        existing_hashes = {
            str(row.source): str(row.content_hash or "") for row in records
        }
    except Exception as exc:  # noqa: BLE001 - 读台账失败时全量重建更安全
        logger.warning("增量同步读取台账失败，改为全量写入: %s", exc)
        existing_hashes = {}
    finally:
        db.close()

    changed_sources: List[str] = []
    changed_chunks: List[Any] = []
    for source in sources:
        source_chunks = grouped[source]
        if existing_hashes.get(source) == _source_content_hash(source_chunks):
            continue
        changed_sources.append(source)
        changed_chunks.extend(source_chunks)

    return changed_chunks, changed_sources, {
        "scanned": len(sources),
        "changed": len(changed_sources),
        "unchanged": len(sources) - len(changed_sources),
    }


def _preserve_existing_governance(
    user_id: str,
    kb_id: str,
    chunks: List[Any],
    sources: List[str],
) -> None:
    """Carry UI-managed governance fields onto newly embedded source chunks."""
    if not chunks or not sources:
        return
    db = _session_factory()()
    try:
        records = {
            row.source: row
            for row in db.query(DocumentRecord)
            .filter(
                DocumentRecord.user_id == user_id,
                DocumentRecord.kb_id == kb_id,
                DocumentRecord.source.in_(sources),
            )
            .all()
        }
    finally:
        db.close()
    for chunk in chunks:
        metadata = dict(chunk.metadata or {})
        source = str(metadata.get("source") or metadata.get("filepath") or "unknown")
        record = records.get(source)
        if record is None:
            continue
        explicit = {
            item.strip()
            for item in str(metadata.get("governance_source_fields") or "").split(",")
            if item.strip()
        }
        if "responsible_user_id" not in explicit:
            metadata["responsible_user_id"] = record.responsible_user_id or ""
        if "responsible_name" not in explicit:
            metadata["responsible_name"] = record.responsible_name or ""
        if "review_interval_days" not in explicit:
            metadata["review_interval_days"] = int(record.review_interval_days or 90)
        if "effective_at" not in explicit:
            metadata["effective_at"] = (
                record.effective_at.strftime("%Y-%m-%d") if record.effective_at else ""
            )
        if "valid_until" not in explicit:
            metadata["valid_until"] = (
                record.valid_until.strftime("%Y-%m-%d") if record.valid_until else ""
            )
        if "last_reviewed_at" not in explicit:
            metadata["last_reviewed_at"] = (
                record.last_reviewed_at.strftime("%Y-%m-%d")
                if record.last_reviewed_at
                else ""
            )
        if not bool(metadata.get("status_source_explicit")):
            metadata["doc_status"] = record.doc_status
        metadata["kb_id"] = kb_id
        chunk.metadata = metadata


def _replace_changed_sources(
    *,
    store: Any,
    user_id: str,
    kb_id: str,
    chunks: List[Any],
    report: Dict[str, Any],
) -> tuple[int, Dict[str, int]]:
    """只重嵌内容确实变化的来源，并把结果摘要写进入库报告。"""
    changed_chunks, changed_sources, summary = _partition_changed_sources(
        user_id, kb_id, chunks
    )
    report["incremental"] = summary
    _refresh_unchanged_raw_storage_keys(
        user_id,
        kb_id,
        chunks,
        changed_sources=set(changed_sources),
    )
    if not changed_sources:
        return 0, summary
    _preserve_existing_governance(
        user_id,
        kb_id,
        changed_chunks,
        changed_sources,
    )
    inserted = store.replace_chunks_for_sources(
        changed_chunks,
        changed_sources,
        on_commit=lambda: _commit_ingestion_metadata(
            user_id, changed_chunks, report, kb_id
        ),
    )
    return inserted, summary


def _refresh_unchanged_raw_storage_keys(
    user_id: str,
    kb_id: str,
    chunks: List[Any],
    *,
    changed_sources: set[str],
) -> None:
    """Point an unchanged document at the newest immutable upload object.

    Content-identical re-uploads do not create a new vector version, but they
    do create a new object key. Without this pointer update that upload would
    become an unreferenced orphan immediately.
    """
    candidates: Dict[str, str] = {}
    for chunk in chunks:
        metadata = dict(getattr(chunk, "metadata", {}) or {})
        source = str(metadata.get("source") or metadata.get("filepath") or "unknown")
        filepath = str(metadata.get("filepath") or "")
        if source in changed_sources or not filepath.startswith("raw://"):
            continue
        key = filepath.removeprefix("raw://").strip()
        if key:
            candidates[source] = key
    if not candidates:
        return

    db = _session_factory()()
    try:
        records = {
            row.source: row
            for row in db.query(DocumentRecord)
            .filter(
                DocumentRecord.user_id == user_id,
                DocumentRecord.kb_id == kb_id,
                DocumentRecord.source.in_(candidates),
            )
            .all()
        }
        changed = False
        for source, key in candidates.items():
            record = records.get(source)
            if record is None or str(record.raw_storage_key or "") == key:
                continue
            record.superseded_raw_storage_keys_json = merge_raw_storage_history(
                record.superseded_raw_storage_keys_json,
                record.raw_storage_key,
                key,
            )
            record.raw_storage_key = key
            changed = True
        if changed:
            db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


# =========================== Search ===========================
