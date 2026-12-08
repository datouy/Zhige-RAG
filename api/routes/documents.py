"""Document lifecycle, original-file preview and reindex routes.

Includes chunk inspection, status lifecycle, deletion, original file access and
server-rendered PDF evidence images with bbox highlighting.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from api.deps import get_runtime_config, get_runtime_pipeline, get_splitter
from src.data_quality import run_data_pipeline
from src.db.database import get_db
from src.db.models import DocumentRecord, GovernanceReminder, User
from src.document_loader import load_document
from src.document_meta import enrich_file
from src.factories import TenantAwareFactory
from src.middleware.audit import AuditAction, get_audit_logger
from src.middleware.identity import get_current_user
from src.pdf_layout import parse_bbox, render_pdf_page_png
from src.raw_storage import (
    MaterializedRawFile,
    RawObjectMissing,
    RawStorageError,
    build_raw_storage,
    parse_raw_storage_history,
)
from src.team_auth import has_role, require_editor
from src.utils import get_logger, resolve_path

from .chat import (
    _allowed_groups,
    _commit_ingestion_metadata,
    _ingest_guard_provider,
    _resolve_kb,
)

logger = get_logger("api.routes.documents")
router = APIRouter()


def _legacy_raw_file(cfg: Dict[str, Any], user_id: str, source: str) -> Optional[Path]:
    """Return only the exact pre-object-storage path for backward compatibility."""
    source = str(source or "").strip()
    if not source or "://" in source:
        return None
    name = Path(source).name
    if not name or name != source or name in {".", ".."}:
        raise HTTPException(status_code=400, detail="原始文件路径不合法")
    raw_base = (
        resolve_path(cfg.get("paths", {}).get("raw_docs", "data/raw"))
        / user_id[:8]
    ).resolve()
    candidate = (raw_base / name).resolve()
    if not candidate.is_relative_to(raw_base):
        raise HTTPException(status_code=400, detail="原始文件路径不合法")
    return candidate if candidate.is_file() else None


def _materialize_raw_document(
    cfg: Dict[str, Any],
    record: DocumentRecord,
    *,
    kb_id: str,
) -> tuple[Any, MaterializedRawFile, str]:
    """Resolve a document's raw object, falling back to the legacy local layout."""
    storage = build_raw_storage(cfg)
    key = str(record.raw_storage_key or "").strip()
    if not key:
        try:
            key = storage.key_for(record.user_id, kb_id, record.source)
        except RawStorageError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        return storage, storage.materialize(key), key
    except RawObjectMissing:
        legacy = _legacy_raw_file(cfg, record.user_id, record.source)
        if legacy is not None:
            return storage, MaterializedRawFile(path=legacy, temporary=False), ""
        raise HTTPException(status_code=404, detail="原始文件不可用") from None
    except RawStorageError as exc:
        raise HTTPException(status_code=500, detail="读取原始文件失败") from exc


def _raw_storage_keys_for_purge(record: DocumentRecord, fallback_key: str) -> list[str]:
    """Return every object key owned by this document's upload history."""
    return list(
        dict.fromkeys(
            key
            for key in [
                str(record.raw_storage_key or "").strip(),
                fallback_key,
                *parse_raw_storage_history(record.superseded_raw_storage_keys_json),
            ]
            if key
        )
    )


# =========================== Documents ===========================
@router.get("/api/v1/documents", tags=["文档"])
async def list_documents(
    kb_id: Optional[str] = Query(None, description="按知识库过滤"),
    source_type: Optional[str] = Query(
        None, pattern="^(file|web)$", description="按文件或网页过滤"
    ),
    sort: str = Query("recent", pattern="^(recent|name)$"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """列出已入库文档（按 source 聚合，合并数据层台账的状态/权限/更新时间）。需要认证。"""
    user: User = current_user
    try:
        from src.kb_service import ensure_default_kb, list_accessible_kbs

        cfg = get_runtime_config()
        ensure_default_kb(db, user.id, cfg)
        accessible = list_accessible_kbs(db, user)
        access_by_kb = {kb.id: (kb, role) for kb, role in accessible}
        if kb_id and kb_id not in access_by_kb:
            raise HTTPException(status_code=403, detail="无权访问该知识库")
        allowed_kb_ids = {kb_id} if kb_id else set(access_by_kb)
        owner_ids = {kb.user_id for kb, _ in accessible}
        records = (
            db.query(DocumentRecord)
            .filter(
                DocumentRecord.user_id.in_(owner_ids),
                DocumentRecord.kb_id.in_(allowed_kb_ids),
            )
            .all()
        )

        def _document_type(record: DocumentRecord) -> str:
            ext = str(record.file_ext or "").lower()
            return "web" if ext == ".url" or str(record.source or "").startswith(("http://", "https://")) else "file"

        if source_type:
            records = [record for record in records if _document_type(record) == source_type]
        if sort == "recent":
            records.sort(
                key=lambda record: (
                    record.updated_at_source or record.updated_at or record.created_at
                ).timestamp()
                if (record.updated_at_source or record.updated_at or record.created_at)
                else 0,
                reverse=True,
            )
        else:
            records.sort(
                key=lambda record: (
                    str(record.title or record.source or "").lower(),
                    str(record.source or "").lower(),
                )
            )

        documents = [
            {
                "id": record.id,
                "source": record.source,
                "title": record.title,
                "kb_id": record.kb_id,
                "chunks": int(record.chunk_count or 0),
                "file_ext": record.file_ext,
                "source_type": _document_type(record),
                "doc_status": record.doc_status,
                "acl": record.acl,
                "updated_at_source": record.updated_at_source.strftime("%Y-%m-%d %H:%M:%S")
                if record.updated_at_source
                else None,
                "created_at": record.created_at.isoformat() if record.created_at else None,
                "updated_at": record.updated_at.isoformat() if record.updated_at else None,
                "content_hash": record.content_hash,
                "index_status": record.index_status,
                "last_indexed_at": record.last_indexed_at.isoformat()
                if record.last_indexed_at
                else None,
                "last_index_error": record.last_index_error,
                "responsible_user_id": record.responsible_user_id,
                "responsible_name": record.responsible_name,
                "review_interval_days": record.review_interval_days,
                "effective_at": record.effective_at.isoformat() if record.effective_at else None,
                "valid_until": record.valid_until.isoformat() if record.valid_until else None,
                "last_reviewed_at": record.last_reviewed_at.isoformat() if record.last_reviewed_at else None,
                "current_version_id": record.current_version_id,
                "governance_reminders": 0,
                "access_role": access_by_kb.get(record.kb_id, (None, ""))[1],
            }
            for record in records
        ]
        if records:
            reminder_counts = {
                row[0]: int(row[1] or 0)
                for row in db.query(
                    GovernanceReminder.document_id,
                    func.count(GovernanceReminder.id),
                )
                .filter(
                    GovernanceReminder.document_id.in_([record.id for record in records]),
                    GovernanceReminder.status == "open",
                )
                .group_by(GovernanceReminder.document_id)
                .all()
            }
            by_id = {item["id"]: item for item in documents}
            for document_id, count in reminder_counts.items():
                if document_id in by_id:
                    by_id[document_id]["governance_reminders"] = count
        return {
            "documents": documents,
            "total": len(documents),
            "total_chunks": sum(item["chunks"] for item in documents),
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("列出文档失败: %s", exc)
        raise HTTPException(status_code=500, detail=str(exc))


@router.get("/api/v1/documents/{doc_id:path}/chunks", tags=["文档"])
async def get_document_chunks(
    doc_id: str,
    limit: int = 50,
    kb_id: Optional[str] = None,
    current_user: User = Depends(get_current_user),
) -> Dict[str, Any]:
    """获取指定文档的分块内容。需要认证。

    `doc_id` 为文档 source（文件名）。`kb_id` 指定知识库，缺省为默认库；
    之前这里固定用默认库的 collection，导致非默认库的文档分块读不到。
    """
    user: User = current_user
    try:
        cfg = get_runtime_config()
        kb = _resolve_kb(user, cfg, kb_id)
        store = TenantAwareFactory.get_chroma_store_by_name(kb["collection_name"], cfg)

        def _fetch() -> list[Any]:
            from src.vector_store import build_security_where

            security_where = build_security_where(
                extra_where={"source": {"$eq": doc_id}},
                status_filter=not has_role(user, "editor"),
                acl_groups=_allowed_groups(user),
            )
            return store.get_source_chunks(
                doc_id,
                where=security_where,
                limit=limit,
            )

        result = await run_in_threadpool(_fetch)
        chunks = [
            {"id": hit.id, "text": hit.text, "metadata": hit.metadata}
            for hit in result
        ]
        return {"doc_id": doc_id, "chunks": chunks, "total": len(chunks)}
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("获取分块失败: %s", exc)
        raise HTTPException(status_code=500, detail=str(exc))


@router.get("/api/v1/documents/{doc_id}/file", tags=["文档"])
async def get_document_file(
    doc_id: str,
    kb_id: Optional[str] = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FileResponse:
    """Serve the original uploaded file for authenticated citation preview."""
    user: User = current_user
    try:
        cfg = get_runtime_config()
        kb = _resolve_kb(user, cfg, kb_id)
        record = (
            db.query(DocumentRecord)
            .filter(
                DocumentRecord.user_id == kb["owner_id"],
                DocumentRecord.kb_id == kb["id"],
                DocumentRecord.source == doc_id,
            )
            .first()
        )
        if record is None:
            raise HTTPException(status_code=404, detail="文档不存在")
        storage, materialized, _ = await run_in_threadpool(
            _materialize_raw_document,
            cfg,
            record,
            kb_id=kb["id"],
        )
        path = materialized.path
        media_type = {
            ".pdf": "application/pdf",
            ".txt": "text/plain; charset=utf-8",
            ".md": "text/markdown; charset=utf-8",
            ".markdown": "text/markdown; charset=utf-8",
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
            ".gif": "image/gif",
            ".bmp": "image/bmp",
            ".tif": "image/tiff",
            ".tiff": "image/tiff",
        }.get(path.suffix.lower(), "application/octet-stream")
        return FileResponse(
            path,
            media_type=media_type,
            headers={
                "Content-Disposition": f"inline; filename*=UTF-8''{quote(doc_id, safe='')}",
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
            },
            background=(
                BackgroundTask(storage.cleanup, materialized)
                if materialized.temporary
                else None
            ),
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("读取原始文件失败: %s", exc)
        raise HTTPException(status_code=500, detail="读取原始文件失败") from exc


@router.get("/api/v1/documents/{doc_id}/page-image", tags=["文档"])
async def get_document_page_image(
    doc_id: str,
    page: int = Query(..., ge=1),
    bbox: Optional[str] = None,
    kb_id: Optional[str] = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    """Render a PDF page and highlight the cited evidence region."""
    user: User = current_user
    try:
        cfg = get_runtime_config()
        kb = _resolve_kb(user, cfg, kb_id)
        record = (
            db.query(DocumentRecord)
            .filter(
                DocumentRecord.user_id == kb["owner_id"],
                DocumentRecord.kb_id == kb["id"],
                DocumentRecord.source == doc_id,
            )
            .first()
        )
        if record is None:
            raise HTTPException(status_code=404, detail="文档不存在")
        storage, materialized, _ = await run_in_threadpool(
            _materialize_raw_document,
            cfg,
            record,
            kb_id=kb["id"],
        )
        path = materialized.path
        if path.suffix.lower() != ".pdf":
            storage.cleanup(materialized)
            raise HTTPException(status_code=409, detail="该引用不是可预览的 PDF")

        def _render() -> bytes:
            return render_pdf_page_png(path, page, parse_bbox(bbox))

        try:
            image = await run_in_threadpool(_render)
        finally:
            storage.cleanup(materialized)
        return Response(
            content=image,
            media_type="image/png",
            headers={
                "Cache-Control": "private, max-age=300",
                "X-Content-Type-Options": "nosniff",
            },
        )
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("渲染 PDF 引用页失败: %s", exc)
        raise HTTPException(status_code=500, detail="渲染 PDF 引用页失败") from exc


class ChunkUpdateBody(BaseModel):
    """P1-1 分块编辑：更新分块文本并重嵌。"""

    text: str = Field(..., min_length=1, description="新的分块文本")


class BulkChunkItem(BaseModel):
    id: Optional[str] = None
    source_id: Optional[str] = None
    text: str = Field(..., min_length=1, max_length=200000)


class BulkChunkBody(BaseModel):
    chunks: List[BulkChunkItem] = Field(..., min_length=1, max_length=5000)


@router.put("/api/v1/documents/{record_id}/chunks", tags=["文档"])
async def replace_document_chunks(
    record_id: str,
    body: BulkChunkBody,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Replace one document's chunk list atomically.

    New items without ``id`` inherit metadata from ``source_id``; that makes
    splitting and merging explicit while preserving source/ACL/page fields.
    """
    from src.text_splitter import Chunk

    record, kb = _editable_document(db, current_user, record_id)
    cfg = get_runtime_config()
    store = TenantAwareFactory.get_chroma_store_by_name(kb["collection_name"], cfg)
    current = await run_in_threadpool(
        store.get_source_chunks,
        record.source,
        limit=5001,
    )
    if len(current) > 5000:
        raise HTTPException(status_code=409, detail="单文档超过 5000 个分块，请使用重新索引")
    by_id = {hit.id: hit for hit in current}
    submitted_ids = [item.id for item in body.chunks if item.id]
    submitted_source_ids = [item.source_id for item in body.chunks if item.source_id]
    if len(submitted_ids) != len(set(submitted_ids)):
        raise HTTPException(status_code=422, detail="分块 id 不能重复")
    unknown = sorted((set(submitted_ids) | set(submitted_source_ids)) - set(by_id))
    if unknown:
        raise HTTPException(status_code=409, detail=f"分块不存在或不属于该文档: {unknown[0]}")

    fallback = dict((current[0].metadata if current else {}) or {})
    fallback.update(
        {
            "source": record.source,
            "kb_id": kb["id"],
            "doc_status": record.doc_status or "active",
            "acl": record.acl or "",
        }
    )
    chunks: List[Any] = []
    for index, item in enumerate(body.chunks):
        text = item.text.strip()
        if not text:
            raise HTTPException(status_code=422, detail=f"第 {index + 1} 个分块内容为空")
        base = by_id.get(item.id or "") or by_id.get(item.source_id or "")
        metadata = dict(base.metadata or {}) if base is not None else dict(fallback)
        metadata.update(
            {
                "source": record.source,
                "kb_id": kb["id"],
                "chunk_index": index,
                "chunk_count": len(body.chunks),
            }
        )
        # A bbox describes the text that was originally parsed.  Once an editor
        # splits, merges or rewrites that text, the old rectangle no longer proves
        # where the new chunk came from.  Keep the page number for navigation but
        # clear the stale evidence box instead of highlighting an unrelated area.
        if base is not None and text != str(base.text or "") and "page_bbox" in metadata:
            metadata.pop("page_bbox", None)
            metadata["page_bbox_stale_after_edit"] = True
        chunks.append(Chunk(text=text, index=index, metadata=metadata))

    report = {
        "docs": 1,
        "snapshot_version": True,
        "actor_id": current_user.id,
        "change_note": "分块编辑器批量更新",
    }
    try:
        inserted = await run_in_threadpool(
            store.replace_chunks_for_sources,
            chunks,
            [record.source],
            lambda: _commit_ingestion_metadata(
                record.user_id, chunks, report, kb["id"]
            ),
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("批量替换分块失败: %s", exc)
        raise HTTPException(status_code=500, detail="批量替换分块失败") from exc
    db.expire_all()
    refreshed = db.query(DocumentRecord).filter(DocumentRecord.id == record_id).first()
    _invalidate_document_runtime(kb)
    try:
        get_audit_logger().log(
            AuditAction.DOCUMENT_REINDEX,
            user_id=current_user.id,
            resource=record_id,
            details={
                "source": record.source,
                "before_chunks": len(current),
                "after_chunks": len(chunks),
                "operation": "chunk_bulk_replace",
            },
            db=db,
        )
    except Exception:
        logger.debug("批量分块审计写入失败", exc_info=True)
    return {
        "id": record_id,
        "source": record.source,
        "chunks": len(chunks),
        "inserted": int(inserted),
        "chunk_count": int(refreshed.chunk_count or 0) if refreshed else len(chunks),
    }


@router.patch("/api/v1/documents/chunks/{chunk_id}", tags=["文档"])
async def update_document_chunk(
    chunk_id: str,
    body: ChunkUpdateBody,
    kb_id: Optional[str] = None,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """更新单个分块文本并重嵌向量 + 同步 BM25。需要认证。

    `kb_id` 指定知识库，缺省为默认库；之前固定用默认库 collection，
    非默认库的分块改不到。
    """
    user: User = current_user
    try:
        cfg = get_runtime_config()
        kb = _resolve_kb(user, cfg, kb_id, required_role="editor")
        store = TenantAwareFactory.get_chroma_store_by_name(kb["collection_name"], cfg)

        def _locate() -> tuple[str, list[Any]]:
            from src.vector_store import build_security_where

            security_where = build_security_where(
                status_filter=False,
                acl_groups=_allowed_groups(user),
            )
            current = store.get_chunk(chunk_id, where=security_where)
            if current is None:
                raise HTTPException(status_code=404, detail=f"分块不存在: {chunk_id}")
            source = str((current.metadata or {}).get("source") or "")
            if not source:
                raise HTTPException(status_code=409, detail="分块缺少来源标识")
            chunks = store.get_source_chunks(source, limit=5001)
            if len(chunks) > 5000:
                raise HTTPException(status_code=409, detail="单文档超过 5000 个分块，请使用重新索引")
            return source, chunks

        source, chunks = await run_in_threadpool(_locate)
        record = (
            db.query(DocumentRecord)
            .filter(
                DocumentRecord.user_id == kb["owner_id"],
                DocumentRecord.kb_id == kb["id"],
                DocumentRecord.source == source,
            )
            .first()
        )
        if record is None:
            raise HTTPException(status_code=404, detail="文档台账不存在")
        replacement = BulkChunkBody(
            chunks=[
                BulkChunkItem(
                    id=item.id,
                    text=body.text if item.id == chunk_id else item.text,
                )
                for item in chunks
            ]
        )
        return await replace_document_chunks(record.id, replacement, current_user, db)
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("更新分块失败: %s", exc)
        raise HTTPException(status_code=500, detail=str(exc))


class DocumentStatusBody(BaseModel):
    status: str = Field(..., pattern="^(active|draft|expired)$")


def _editable_document(db: Session, user: User, record_id: str) -> tuple[DocumentRecord, Dict[str, Any]]:
    from src.kb_service import ensure_default_kb, get_accessible_kb

    record = db.query(DocumentRecord).filter(DocumentRecord.id == record_id).first()
    if record is None:
        raise HTTPException(status_code=404, detail="文档不存在")
    kb_id = record.kb_id
    if not kb_id:
        kb_id = ensure_default_kb(db, record.user_id, get_runtime_config()).id
        record.kb_id = kb_id
        db.commit()
    kb, _ = get_accessible_kb(db, user, kb_id, "editor")
    if kb.user_id != record.user_id:
        raise HTTPException(status_code=409, detail="文档归属与知识库所有者不一致")
    return record, {
        "id": kb.id,
        "name": kb.name,
        "collection_name": kb.collection_name,
        "owner_id": kb.user_id,
        "access_role": "editor",
    }


def _invalidate_document_runtime(kb: Dict[str, Any]) -> None:
    try:
        get_runtime_pipeline(user_id=kb["owner_id"], kb=kb).invalidate_answer_cache()
    except Exception:
        logger.debug("文档变更后缓存失效失败", exc_info=True)
    try:
        from api.routes.agent import reset_agent_cache

        reset_agent_cache(kb["owner_id"])
    except Exception:
        pass


@router.patch("/api/v1/documents/{record_id}/status", tags=["文档"])
async def set_document_status(
    record_id: str,
    body: DocumentStatusBody,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """切换 active/draft/expired；状态同步到向量 metadata，检索立即生效。"""
    record, kb = _editable_document(db, current_user, record_id)
    cfg = get_runtime_config()
    store = TenantAwareFactory.get_chroma_store_by_name(kb["collection_name"], cfg)
    updated = await run_in_threadpool(
        store.update_metadata_for_source,
        record.source,
        {"doc_status": body.status},
    )
    record.doc_status = body.status
    db.commit()
    _invalidate_document_runtime(kb)
    try:
        get_audit_logger().log(
            AuditAction.DOCUMENT_STATUS,
            user_id=current_user.id,
            resource=record.id,
            details={"source": record.source, "status": body.status},
            db=db,
        )
    except Exception:
        pass
    return {
        "id": record.id,
        "source": record.source,
        "doc_status": record.doc_status,
        "updated_chunks": updated,
    }


@router.delete("/api/v1/documents/{record_id}", tags=["文档"])
async def delete_document(
    record_id: str,
    purge_raw: bool = Query(False, description="同时删除上传目录中的原始文件"),
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """按台账 id 删除索引与记录；可选清理原始文件，审计结果可追溯。"""
    from src.kb_service import refresh_kb_stats

    record, kb = _editable_document(db, current_user, record_id)
    cfg = get_runtime_config()
    source_name = record.source
    owner_id = record.user_id

    # 先完成存储配置与 key 校验，但真正的删除延迟到数据库事务成功之后，
    # 避免“原文件已删、台账仍在”的不可逆不一致。
    storage = None
    raw_keys: list[str] = []
    legacy_raw_candidate = None
    if purge_raw and not source_name.startswith(("http://", "https://")):
        try:
            storage = build_raw_storage(cfg)
            fallback_key = str(record.raw_storage_key or "").strip()
            if not fallback_key:
                fallback_key = storage.key_for(owner_id, kb["id"], source_name)
            raw_keys = _raw_storage_keys_for_purge(record, fallback_key)
        except RawStorageError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        legacy_raw_candidate = _legacy_raw_file(cfg, owner_id, source_name)

    store = TenantAwareFactory.get_chroma_store_by_name(kb["collection_name"], cfg)
    deleted_chunks = await run_in_threadpool(
        store.delete_by_metadata, {"source": source_name}
    )

    db.delete(record)
    db.commit()
    refresh_kb_stats(db, owner_id, kb["id"])
    _invalidate_document_runtime(kb)

    removed_raw = False
    if storage is not None:
        for raw_key in raw_keys:
            try:
                removed_raw = bool(
                    await run_in_threadpool(storage.delete, raw_key)
                ) or removed_raw
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "原始文件延迟清理失败 %s key=%s: %s",
                    source_name,
                    raw_key,
                    exc,
                )
    if legacy_raw_candidate is not None and legacy_raw_candidate.is_file():
        try:
            await run_in_threadpool(legacy_raw_candidate.unlink)
            removed_raw = True
        except Exception as exc:  # noqa: BLE001
            logger.warning("历史原始文件延迟清理失败 %s: %s", source_name, exc)

    try:
        get_audit_logger().log(
            AuditAction.DOCUMENT_DELETE,
            user_id=current_user.id,
            resource=record_id,
            details={
                "source": source_name,
                "kb_id": kb["id"],
                "chunks": deleted_chunks,
                "raw_removed": removed_raw,
            },
            db=db,
        )
    except Exception:
        pass
    return {
        "deleted": record_id,
        "source": source_name,
        "chunks": int(deleted_chunks),
        "raw_removed": removed_raw,
    }


@router.post("/api/v1/documents/{record_id}/reindex", tags=["文档"])
async def reindex_document(
    record_id: str,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """从保留的原始文件重建该文档索引；网页或原始文件缺失时明确拒绝。"""
    from src.kb_service import refresh_kb_stats

    record, kb = _editable_document(db, current_user, record_id)
    cfg = get_runtime_config()
    if record.source.startswith(("http://", "https://")) or str(record.file_ext).lower() == ".url":
        raise HTTPException(status_code=409, detail="网页资料没有本地原文，请重新导入网址")
    storage, materialized, raw_storage_key = await run_in_threadpool(
        _materialize_raw_document,
        cfg,
        record,
        kb_id=kb["id"],
    )
    raw_path = materialized.path

    try:
        record.index_status = "reindexing"
        record.last_index_error = None
        db.commit()
        docs = await run_in_threadpool(
            enrich_file,
            raw_path,
            fallback_title=Path(record.source).stem,
            default_acl=cfg.get("data_quality", {}).get("default_acl", "*"),
            ocr_cfg=cfg.get("document_loader", {}).get("ocr") or {},
            xiaomi_cfg=cfg.get("document_loader", {}).get("xiaomi") or {},
            vision_cfg=cfg.get("document_loader", {}).get("vision") or {},
        )
        if not docs:
            docs = await run_in_threadpool(
                load_document,
                raw_path,
                pdf_engine=cfg.get("document_loader", {}).get("pdf_engine", "pdfplumber"),
                encoding=cfg.get("document_loader", {}).get("encoding", "utf-8"),
                ocr_cfg=cfg.get("document_loader", {}).get("ocr") or {},
                xiaomi_cfg=cfg.get("document_loader", {}).get("xiaomi") or {},
                vision_cfg=cfg.get("document_loader", {}).get("vision") or {},
            )
        for doc in docs:
            doc.metadata = dict(doc.metadata or {})
            doc.metadata["source"] = record.source
            if raw_storage_key:
                doc.metadata["filepath"] = f"raw://{raw_storage_key}"
            doc.metadata["title"] = record.title or doc.metadata.get("title") or record.source
            # 数据准入门只接受 active。重索引草稿/失效资料时先以 active 通过
            # 解析与切分，生成分块后再恢复台账中的真实业务状态，避免状态
            # 管理与重建索引互相阻断。
            doc.metadata["doc_status"] = "active"
            doc.metadata["acl"] = record.acl or "*"
            doc.metadata["kb_id"] = kb["id"]
        chunks, report = await run_in_threadpool(
            run_data_pipeline,
            docs,
            cfg,
            get_splitter(cfg),
            _ingest_guard_provider(cfg),
        )
        if not chunks:
            raise RuntimeError(f"原始文件解析后没有可索引内容: {report.get('gate', {})}")
        for chunk in chunks:
            chunk.metadata["kb_id"] = kb["id"]
            chunk.metadata["doc_status"] = record.doc_status
        store = TenantAwareFactory.get_chroma_store_by_name(kb["collection_name"], cfg)
        inserted = await run_in_threadpool(
            store.replace_chunks_for_sources,
            chunks,
            [record.source],
            lambda: _commit_ingestion_metadata(
                record.user_id, chunks, report, kb["id"]
            ),
        )
        current = db.query(DocumentRecord).filter(DocumentRecord.id == record_id).first()
        if current is None:
            raise RuntimeError("索引提交后台账记录丢失")
        current.index_status = "indexed"
        current.last_indexed_at = datetime.utcnow()
        current.last_index_error = None
        db.commit()
        refresh_kb_stats(db, record.user_id, kb["id"])
        _invalidate_document_runtime(kb)
        try:
            get_audit_logger().log(
                AuditAction.DOCUMENT_REINDEX,
                user_id=current_user.id,
                resource=record_id,
                details={"source": record.source, "chunks": inserted},
                db=db,
            )
        except Exception:
            logger.debug("重新索引审计写入失败", exc_info=True)
        return {
            "id": record_id,
            "status": "indexed",
            "ingested": int(inserted),
            "chunks": len(chunks),
        }
    except HTTPException:
        raise
    except Exception as exc:
        current = db.query(DocumentRecord).filter(DocumentRecord.id == record_id).first()
        if current is not None:
            current.index_status = "failed"
            current.last_index_error = str(exc)[:2000]
            db.commit()
        logger.error("重新索引文档失败: %s", exc)
        raise HTTPException(status_code=500, detail=f"重新索引失败：{exc}") from exc
    finally:
        storage.cleanup(materialized)
