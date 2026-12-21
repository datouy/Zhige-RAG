"""Document versions, review governance and due-content reminders."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from api.deps import get_runtime_config, get_runtime_pipeline
from src.db.database import get_db
from src.db.models import (
    DocumentRecord,
    DocumentTable,
    DocumentVersion,
    GovernanceReminder,
    KnowledgeBase,
    User,
)
from src.factories import TenantAwareFactory
from src.governance_service import (
    available_responsible_users,
    governance_summary,
    reminder_to_dict,
    sync_reminders,
)
from src.middleware.audit import get_audit_logger
from src.middleware.identity import get_current_user
from src.team_auth import require_editor
from src.utils import get_logger
from src.table_query import (
    TableQueryError,
    execute_sql,
    natural_language_to_sql,
    query_table,
)
from src.version_service import (
    VersionError,
    create_version_snapshot,
    deserialize_chunks,
    get_document_version,
    list_document_versions,
    version_diff,
    version_summary,
)

from .chat_ingest import _commit_ingestion_metadata, _sync_document_assets
from .documents import _editable_document, _invalidate_document_runtime

logger = get_logger("api.routes.governance")
router = APIRouter()


def _version_row(version: Any, record: DocumentRecord) -> Dict[str, Any]:
    row = version_summary(version, include_chunks=False)
    row["is_current"] = version.id == record.current_version_id
    return row


def _viewable_document(
    db: Session, user: User, record_id: str
) -> tuple[DocumentRecord, Dict[str, Any]]:
    from src.kb_service import ensure_default_kb, get_accessible_kb

    record = db.query(DocumentRecord).filter(DocumentRecord.id == record_id).first()
    if record is None:
        raise HTTPException(status_code=404, detail="文档不存在")
    kb_id = record.kb_id
    if not kb_id:
        kb_id = ensure_default_kb(db, record.user_id, get_runtime_config()).id
        record.kb_id = kb_id
        db.commit()
    kb, _role = get_accessible_kb(db, user, kb_id, "viewer")
    if kb.user_id != record.user_id:
        raise HTTPException(status_code=409, detail="文档归属与知识库所有者不一致")
    return record, {
        "id": kb.id,
        "name": kb.name,
        "collection_name": kb.collection_name,
        "owner_id": kb.user_id,
        "access_role": _role,
    }


@router.get("/api/v1/documents/{record_id}/versions", tags=["文档版本"])
def api_list_document_versions(
    record_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    record, _kb = _viewable_document(db, current_user, record_id)
    versions = list_document_versions(db, record)
    return {
        "document_id": record.id,
        "source": record.source,
        "current_version_id": record.current_version_id,
        "versions": [_version_row(row, record) for row in versions],
        "total": len(versions),
    }


@router.get("/api/v1/documents/{record_id}/versions/diff", tags=["文档版本"])
def api_diff_document_versions(
    record_id: str,
    from_version_id: str = Query(...),
    to_version_id: Optional[str] = Query(None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    record, _kb = _viewable_document(db, current_user, record_id)
    try:
        return version_diff(db, record, from_version_id, to_version_id)
    except VersionError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/api/v1/documents/{record_id}/versions/{version_id}", tags=["文档版本"])
def api_get_document_version(
    record_id: str,
    version_id: str,
    include_chunks: bool = Query(False),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    record, _kb = _viewable_document(db, current_user, record_id)
    try:
        version = get_document_version(db, record, version_id)
    except VersionError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    row = version_summary(version, include_chunks=include_chunks)
    row["is_current"] = version.id == record.current_version_id
    return row


class PublishBody(BaseModel):
    change_note: Optional[str] = Field(None, max_length=4000)


class RestoreBody(BaseModel):
    change_note: Optional[str] = Field(None, max_length=4000)
    require_review: bool = False


def _publish_chunks(
    *,
    record: DocumentRecord,
    kb: Dict[str, Any],
    chunks: List[Any],
    actor_id: str,
    raw_blob_id: Optional[str] = None,
    db: Optional[Session] = None,
) -> int:
    cfg = get_runtime_config()
    store = TenantAwareFactory.get_chroma_store_by_name(kb["collection_name"], cfg)
    for chunk in chunks:
        chunk.metadata = dict(chunk.metadata or {})
        chunk.metadata["kb_id"] = kb["id"]
        chunk.metadata["source"] = record.source
        # Restoring content must not silently republish a draft/expired document.
        chunk.metadata["doc_status"] = record.doc_status
        chunk.metadata["responsible_user_id"] = record.responsible_user_id or ""
        chunk.metadata["responsible_name"] = record.responsible_name or ""
        chunk.metadata["review_interval_days"] = int(record.review_interval_days or 90)
        chunk.metadata["effective_at"] = (
            record.effective_at.strftime("%Y-%m-%d") if record.effective_at else ""
        )
        chunk.metadata["valid_until"] = (
            record.valid_until.strftime("%Y-%m-%d") if record.valid_until else ""
        )
    report = {
        "snapshot_version": False,
        "actor_id": actor_id,
        "source": record.source,
        "raw_blob_id": raw_blob_id or "",
    }
    from src.ingest_transaction import replace_chunks_with_callback

    return int(
        replace_chunks_with_callback(
            store,
            chunks,
            [record.source],
            metadata_writer=lambda tx_db: _commit_ingestion_metadata(
                record.user_id,
                chunks,
                report,
                kb["id"],
                db=tx_db,
                strict_versions=True,
            ),
            session=db,
        )
    )


def _apply_version_sidecar(
    db: Session,
    record: DocumentRecord,
    version: Any,
    chunks: List[Any],
) -> None:
    import json

    try:
        sidecar = json.loads(version.sidecar_json or "{}")
    except (TypeError, ValueError):
        sidecar = {}
    if not isinstance(sidecar, dict):
        return
    if "tables" in sidecar:
        _sync_document_assets(
            db,
            {record.source: record},
            chunks,
            {"table_assets": sidecar.get("tables") or []},
        )
    elif any(
        str((chunk.metadata or {}).get("content_type") or "") == "image"
        for chunk in chunks
    ):
        _sync_document_assets(db, {record.source: record}, chunks, {})


def _version_sidecar(version: Any) -> Dict[str, Any]:
    import json

    try:
        data = json.loads(version.sidecar_json or "{}")
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


@router.post("/api/v1/documents/{record_id}/versions/{version_id}/publish", tags=["文档版本"])
async def api_publish_document_version(
    record_id: str,
    version_id: str,
    body: PublishBody,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    record, kb = _editable_document(db, current_user, record_id)
    try:
        version = get_document_version(db, record, version_id)
    except VersionError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if version.status == "rejected":
        raise HTTPException(status_code=409, detail="已拒绝的版本不能直接发布，请重新提交")
    if version.status == "published" and version.id == record.current_version_id:
        return {"published": version.id, "ingested": 0, "version": _version_row(version, record)}

    chunks = deserialize_chunks(version.chunks_json)
    sidecar = _version_sidecar(version)
    inserted = await run_in_threadpool(
        _publish_chunks,
        record=record,
        kb=kb,
        chunks=chunks,
        actor_id=current_user.id,
        raw_blob_id=str(sidecar.get("raw_blob_id") or "") or None,
        db=db,
    )
    now = datetime.utcnow()
    version.status = "published"
    version.reviewer_id = current_user.id
    version.reviewed_at = now
    version.published_at = version.published_at or now
    if body.change_note and body.change_note.strip():
        version.change_note = body.change_note.strip()[:4000]
    db.flush()
    current = db.query(DocumentRecord).filter(DocumentRecord.id == record.id).first()
    if current is None:
        raise HTTPException(status_code=409, detail="文档台账在发布期间被删除")
    current.current_version_id = version.id
    current.index_status = "indexed"
    current.last_indexed_at = now
    current.last_index_error = None
    _apply_version_sidecar(db, current, version, chunks)
    db.commit()
    _invalidate_document_runtime(kb)
    try:
        get_audit_logger().log(
            "document_version_publish",
            user_id=current_user.id,
            resource=record.id,
            details={"version_id": version.id, "version_no": version.version_no},
            db=db,
        )
    except Exception:
        logger.debug("版本发布审计写入失败", exc_info=True)
    return {
        "published": version.id,
        "ingested": inserted,
        "version": _version_row(version, current),
    }


@router.post("/api/v1/documents/{record_id}/versions/{version_id}/reject", tags=["文档版本"])
def api_reject_document_version(
    record_id: str,
    version_id: str,
    body: PublishBody,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    record, _kb = _editable_document(db, current_user, record_id)
    try:
        version = get_document_version(db, record, version_id)
    except VersionError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if version.id == record.current_version_id:
        raise HTTPException(status_code=409, detail="当前线上版本不能直接拒绝")
    pending_blob_id = str(_version_sidecar(version).get("raw_blob_id") or "")
    if pending_blob_id:
        from src.raw_storage import discard_pending_blob

        discard_pending_blob(pending_blob_id, db=db)
    version.status = "rejected"
    version.reviewer_id = current_user.id
    version.reviewed_at = datetime.utcnow()
    if body.change_note and body.change_note.strip():
        version.change_note = body.change_note.strip()[:4000]
    db.commit()
    return {"rejected": version.id, "version": _version_row(version, record)}


@router.post("/api/v1/documents/{record_id}/versions/{version_id}/restore", tags=["文档版本"])
async def api_restore_document_version(
    record_id: str,
    version_id: str,
    body: RestoreBody,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    record, kb = _editable_document(db, current_user, record_id)
    try:
        source_version = get_document_version(db, record, version_id)
    except VersionError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    chunks = deserialize_chunks(source_version.chunks_json)
    note = (body.change_note or "").strip() or f"恢复到 v{source_version.version_no}"

    if source_version.status == "pending_review" and not body.require_review:
        # Reviewing a pending version is the same operation as publishing it.
        return await api_publish_document_version(
            record_id,
            version_id,
            PublishBody(change_note=note),
            current_user,
            db,
        )

    if body.require_review:
        version, _created = create_version_snapshot(
            db,
            record=record,
            chunks=chunks,
            actor_id=current_user.id,
            change_note=note,
            status="pending_review",
            parent_version_id=source_version.id,
            force_new=True,
            sidecar=_version_sidecar(source_version),
        )
        db.commit()
        return {
            "status": "pending_review",
            "source_version_id": source_version.id,
            "version": _version_row(version, record),
        }

    inserted = await run_in_threadpool(
        _publish_chunks,
        record=record,
        kb=kb,
        chunks=chunks,
        actor_id=current_user.id,
        raw_blob_id=str(_version_sidecar(source_version).get("raw_blob_id") or "") or None,
        db=db,
    )
    db.refresh(record)
    _apply_version_sidecar(db, record, source_version, chunks)
    restored, created = create_version_snapshot(
        db,
        record=record,
        chunks=chunks,
        actor_id=current_user.id,
        change_note=note,
        status="published",
        parent_version_id=source_version.id,
        force_new=True,
        sidecar=_version_sidecar(source_version),
    )
    record.index_status = "indexed"
    record.last_indexed_at = datetime.utcnow()
    record.last_index_error = None
    db.commit()
    _invalidate_document_runtime(kb)
    return {
        "status": "published",
        "restored_from": source_version.id,
        "ingested": inserted,
        "created": created,
        "version": _version_row(restored, record),
    }


class GovernanceUpdateBody(BaseModel):
    responsible_user_id: Optional[str] = Field(None, max_length=36)
    responsible_name: Optional[str] = Field(None, max_length=128)
    review_interval_days: Optional[int] = Field(None, ge=1, le=3650)
    effective_at: Optional[datetime] = None
    valid_until: Optional[datetime] = None


@router.patch("/api/v1/documents/{record_id}/governance", tags=["内容治理"])
def api_update_document_governance(
    record_id: str,
    body: GovernanceUpdateBody,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    record, kb = _editable_document(db, current_user, record_id)
    supplied = body.model_fields_set
    if "responsible_user_id" in supplied:
        value = (body.responsible_user_id or "").strip() or None
        if value:
            assignee = db.query(User).filter(User.id == value, User.is_active.is_(True)).first()
            if assignee is None:
                raise HTTPException(status_code=400, detail="负责人账号不存在或已停用")
            record.responsible_user_id = assignee.id
            record.responsible_name = record.responsible_name or assignee.username
        else:
            record.responsible_user_id = None
    if "responsible_name" in supplied:
        record.responsible_name = (body.responsible_name or "").strip() or None
    if "review_interval_days" in supplied and body.review_interval_days is not None:
        record.review_interval_days = int(body.review_interval_days)
    if "effective_at" in supplied:
        record.effective_at = body.effective_at
    if "valid_until" in supplied:
        record.valid_until = body.valid_until
        if body.valid_until and body.valid_until < datetime.utcnow() and record.doc_status == "active":
            record.doc_status = "expired"
        elif body.valid_until and body.valid_until >= datetime.utcnow() and record.doc_status == "expired":
            record.doc_status = "active"

    cfg = get_runtime_config()
    store = TenantAwareFactory.get_chroma_store_by_name(kb["collection_name"], cfg)
    patch = {
        "responsible_user_id": record.responsible_user_id or "",
        "responsible_name": record.responsible_name or "",
        "review_interval_days": record.review_interval_days or 90,
        "effective_at": record.effective_at.strftime("%Y-%m-%d") if record.effective_at else "",
        "valid_until": record.valid_until.strftime("%Y-%m-%d") if record.valid_until else "",
        "doc_status": record.doc_status,
    }
    from src.ingest_transaction import is_unified_store

    warning_days = int(
        (cfg.get("governance") or {}).get("expiry_warning_days", 30) or 30
    )

    if is_unified_store(store):
        store.update_metadata_for_source(record.source, patch, session=db)
        reminders = sync_reminders(db, [record], warning_days=warning_days)
        db.commit()
    else:
        store.update_metadata_for_source(record.source, patch)
        db.commit()
        reminders = sync_reminders(db, [record], warning_days=warning_days)
        db.commit()
    _invalidate_document_runtime(kb)
    try:
        get_audit_logger().log(
            "document_governance_update",
            user_id=current_user.id,
            resource=record.id,
            details=patch,
            db=db,
        )
    except Exception:
        logger.debug("治理字段审计写入失败", exc_info=True)
    return {
        "document_id": record.id,
        "responsible_user_id": record.responsible_user_id,
        "responsible_name": record.responsible_name,
        "review_interval_days": record.review_interval_days,
        "effective_at": record.effective_at.isoformat() if record.effective_at else None,
        "valid_until": record.valid_until.isoformat() if record.valid_until else None,
        "last_reviewed_at": record.last_reviewed_at.isoformat() if record.last_reviewed_at else None,
        "doc_status": record.doc_status,
        "reminders": [reminder_to_dict(row, record) for row in reminders],
    }


@router.post("/api/v1/documents/{record_id}/review", tags=["内容治理"])
def api_review_document(
    record_id: str,
    body: GovernanceUpdateBody,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    record, kb = _editable_document(db, current_user, record_id)
    record.last_reviewed_at = datetime.utcnow()
    if body.review_interval_days is not None:
        record.review_interval_days = int(body.review_interval_days)
    if "effective_at" in body.model_fields_set:
        record.effective_at = body.effective_at
    if "valid_until" in body.model_fields_set:
        record.valid_until = body.valid_until
    if record.valid_until and record.valid_until < datetime.utcnow() and record.doc_status == "active":
        record.doc_status = "expired"
    elif record.valid_until and record.valid_until >= datetime.utcnow() and record.doc_status == "expired":
        record.doc_status = "active"
    cfg = get_runtime_config()
    store = TenantAwareFactory.get_chroma_store_by_name(kb["collection_name"], cfg)
    review_patch = {
        "last_reviewed_at": record.last_reviewed_at.strftime("%Y-%m-%d"),
        "effective_at": record.effective_at.strftime("%Y-%m-%d") if record.effective_at else "",
        "valid_until": record.valid_until.strftime("%Y-%m-%d") if record.valid_until else "",
        "doc_status": record.doc_status,
    }
    from src.ingest_transaction import is_unified_store

    if is_unified_store(store):
        store.update_metadata_for_source(record.source, review_patch, session=db)
    else:
        db.commit()
        store.update_metadata_for_source(record.source, review_patch)
    sync_reminders(
        db,
        [record],
        warning_days=int((cfg.get("governance") or {}).get("expiry_warning_days", 30) or 30),
    )
    db.commit()
    # A concurrent reader can repopulate the process cache as soon as it is
    # cleared.  Commit the record, chunk metadata and reminders first so a
    # post-commit load cannot observe the previous committed generation.
    _invalidate_document_runtime(kb)
    return {
        "document_id": record.id,
        "last_reviewed_at": record.last_reviewed_at.isoformat(),
        "next_review_at": (
            record.last_reviewed_at.replace(microsecond=0)
            + timedelta(days=int(record.review_interval_days or 90))
        ).isoformat(),
        "kb_id": kb["id"],
    }


def _accessible_records(
    db: Session,
    user: User,
    kb_id: Optional[str] = None,
) -> tuple[List[DocumentRecord], Dict[str, KnowledgeBase]]:
    from src.kb_service import list_accessible_kbs

    accessible = list_accessible_kbs(db, user)
    kb_map = {kb.id: kb for kb, _role in accessible}
    if kb_id and kb_id not in kb_map:
        raise HTTPException(status_code=403, detail="无权访问该知识库")
    allowed = {kb_id} if kb_id else set(kb_map)
    owner_ids = {kb.user_id for kb in kb_map.values() if kb.id in allowed}
    records = (
        db.query(DocumentRecord)
        .filter(
            DocumentRecord.kb_id.in_(allowed),
            DocumentRecord.user_id.in_(owner_ids),
        )
        .all()
    )
    return records, kb_map


@router.get("/api/v1/versions", tags=["文档版本"])
def api_list_versioned_documents(
    kb_id: Optional[str] = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    from sqlalchemy import func

    records, kb_map = _accessible_records(db, current_user, kb_id)
    if not records:
        return {"documents": [], "total": 0}
    record_by_id = {record.id: record for record in records}
    stats = (
        db.query(
            DocumentVersion.document_id,
            func.count(DocumentVersion.id),
            func.max(DocumentVersion.version_no),
        )
        .filter(DocumentVersion.document_id.in_(list(record_by_id)))
        .group_by(DocumentVersion.document_id)
        .all()
    )
    pending = {
        row[0]: int(row[1] or 0)
        for row in db.query(
            DocumentVersion.document_id,
            func.count(DocumentVersion.id),
        )
        .filter(
            DocumentVersion.document_id.in_(list(record_by_id)),
            DocumentVersion.status == "pending_review",
        )
        .group_by(DocumentVersion.document_id)
        .all()
    }
    documents = []
    for document_id, version_count, latest_no in stats:
        record = record_by_id.get(document_id)
        if record is None:
            continue
        kb = kb_map.get(str(record.kb_id or ""))
        documents.append(
            {
                "id": record.id,
                "source": record.source,
                "title": record.title,
                "kb_id": record.kb_id,
                "kb_name": kb.name if kb else None,
                "version_count": int(version_count or 0),
                "latest_version_no": int(latest_no or 0),
                "pending_reviews": pending.get(document_id, 0),
                "current_version_id": record.current_version_id,
                "doc_status": record.doc_status,
                "index_status": record.index_status,
            }
        )
    documents.sort(
        key=lambda item: (item["pending_reviews"] > 0, item["latest_version_no"]),
        reverse=True,
    )
    return {"documents": documents, "total": len(documents)}


@router.get("/api/v1/governance/reminders", tags=["内容治理"])
def api_list_governance_reminders(
    kb_id: Optional[str] = None,
    mine: bool = Query(False, description="只看分配给当前用户的提醒"),
    include_acknowledged: bool = Query(False),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    records, kb_map = _accessible_records(db, current_user, kb_id)
    cfg = get_runtime_config()
    warning_days = int((cfg.get("governance") or {}).get("expiry_warning_days", 30) or 30)
    sync_reminders(db, records, warning_days=warning_days)
    db.commit()
    document_ids = {record.id for record in records}
    query = db.query(GovernanceReminder).filter(
        GovernanceReminder.document_id.in_(document_ids),
        GovernanceReminder.status.in_(
            ["open", "acknowledged"] if include_acknowledged else ["open"]
        ),
    )
    if mine:
        query = query.filter(GovernanceReminder.assigned_to == current_user.id)
    rows = query.order_by(
        GovernanceReminder.due_at.is_(None),
        GovernanceReminder.due_at.asc(),
        GovernanceReminder.updated_at.desc(),
    ).all()
    record_by_id = {record.id: record for record in records}
    reminders = [reminder_to_dict(row, record_by_id.get(row.document_id)) for row in rows]
    for item in reminders:
        item["kb_name"] = kb_map.get(item["kb_id"]).name if kb_map.get(item["kb_id"]) else None
    return {
        "reminders": reminders,
        "summary": governance_summary(rows),
        "total": len(reminders),
    }


@router.get("/api/v1/governance/documents/{record_id}", tags=["内容治理"])
def api_document_governance_detail(
    record_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    record, kb = _viewable_document(db, current_user, record_id)
    cfg = get_runtime_config()
    rows = sync_reminders(
        db,
        [record],
        warning_days=int((cfg.get("governance") or {}).get("expiry_warning_days", 30) or 30),
    )
    db.commit()
    return {
        "document": {
            "id": record.id,
            "source": record.source,
            "title": record.title,
            "kb_id": kb["id"],
            "kb_name": kb.get("name"),
            "responsible_user_id": record.responsible_user_id,
            "responsible_name": record.responsible_name,
            "review_interval_days": record.review_interval_days,
            "effective_at": record.effective_at.isoformat() if record.effective_at else None,
            "valid_until": record.valid_until.isoformat() if record.valid_until else None,
            "last_reviewed_at": record.last_reviewed_at.isoformat() if record.last_reviewed_at else None,
            "index_status": record.index_status,
            "doc_status": record.doc_status,
        },
        "reminders": [reminder_to_dict(row, record) for row in rows],
        "available_users": available_responsible_users(db, record),
    }


@router.post("/api/v1/governance/reminders/{reminder_id}/acknowledge", tags=["内容治理"])
def api_acknowledge_reminder(
    reminder_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    row = db.query(GovernanceReminder).filter(GovernanceReminder.id == reminder_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="提醒不存在")
    record, kb = _viewable_document(db, current_user, row.document_id)
    if row.assigned_to not in {None, current_user.id} and kb.get("access_role") not in {
        "editor", "owner", "admin"
    }:
        raise HTTPException(status_code=403, detail="只有负责人或编辑者可以确认提醒")
    row.status = "acknowledged"
    row.acknowledged_at = datetime.utcnow()
    db.commit()
    return {"id": row.id, "status": row.status, "document_id": record.id}


@router.get("/api/v1/governance/overview", tags=["内容治理"])
def api_governance_overview(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    records, _kb_map = _accessible_records(db, current_user)
    cfg = get_runtime_config()
    warning_days = int((cfg.get("governance") or {}).get("expiry_warning_days", 30) or 30)
    sync_reminders(db, records, warning_days=warning_days)
    db.commit()
    document_ids = {record.id for record in records}
    open_rows = (
        db.query(GovernanceReminder)
        .filter(
            GovernanceReminder.document_id.in_(document_ids),
            GovernanceReminder.status == "open",
        )
        .all()
    )
    assigned_to_me = [row for row in open_rows if row.assigned_to == current_user.id]
    no_owner = [record for record in records if not record.responsible_user_id and not record.responsible_name]
    return {
        "summary": governance_summary(open_rows),
        "assigned_to_me": len(assigned_to_me),
        "documents": len(records),
        "without_owner": len(no_owner),
        "warning_days": warning_days,
    }


def _table_row_payload(row: DocumentTable) -> Dict[str, Any]:
    import json

    try:
        headers = json.loads(row.headers_json or "[]")
    except (TypeError, ValueError):
        headers = []
    try:
        rows = json.loads(row.rows_json or "[]")
    except (TypeError, ValueError):
        rows = []
    return {
        "table_id": row.table_id,
        "document_id": row.document_id,
        "source": row.source,
        "sheet": row.sheet_name,
        "table_index": row.table_index,
        "headers": headers,
        "row_count": len(rows) if isinstance(rows, list) else 0,
        "sample_rows": rows[:20] if isinstance(rows, list) else [],
        "bbox": json.loads(row.bbox_json) if row.bbox_json else None,
    }


@router.get("/api/v1/documents/{record_id}/tables", tags=["表格理解"])
def api_list_document_tables(
    record_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    record, _kb = _viewable_document(db, current_user, record_id)
    rows = (
        db.query(DocumentTable)
        .filter(DocumentTable.document_id == record.id)
        .order_by(DocumentTable.table_index.asc())
        .all()
    )
    return {
        "document_id": record.id,
        "source": record.source,
        "tables": [_table_row_payload(row) for row in rows],
        "total": len(rows),
    }


class TableQueryBody(BaseModel):
    question: Optional[str] = Field(None, max_length=2000)
    sql: Optional[str] = Field(None, max_length=10000)
    filters: Optional[List[Dict[str, Any]]] = None
    group_by: Optional[List[str]] = None
    metrics: Optional[List[Dict[str, Any]]] = None
    limit: int = Field(100, ge=1, le=1000)


@router.post("/api/v1/documents/{record_id}/tables/{table_id}/query", tags=["表格理解"])
def api_query_document_table(
    record_id: str,
    table_id: str,
    body: TableQueryBody,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    record, kb = _viewable_document(db, current_user, record_id)
    table = (
        db.query(DocumentTable)
        .filter(
            DocumentTable.document_id == record.id,
            DocumentTable.table_id == table_id,
        )
        .first()
    )
    if table is None:
        raise HTTPException(status_code=404, detail="表格不存在或尚未完成结构化入库")
    try:
        if body.sql and body.sql.strip():
            result = execute_sql(table, body.sql, max_rows=body.limit)
            result["method"] = "explicit_sql"
        elif body.filters is not None or body.metrics or body.group_by:
            result = query_table(
                table,
                filters=body.filters or [],
                metrics=body.metrics or [],
                group_by=body.group_by or [],
                limit=body.limit,
            )
            result["method"] = "structured"
        elif body.question:
            completion = None
            try:
                pipeline = get_runtime_pipeline(user_id=kb["owner_id"], kb=kb)
                if not pipeline._is_extractive_mode():
                    pipeline.ensure_llm()
                    def completion(prompt: str) -> str:
                        return pipeline.llm.chat(
                            [{"role": "user", "content": prompt}],
                            pipeline.llm.gen_cfg,
                            stream=False,
                            timeout=45.0,
                        )
            except Exception as llm_exc:  # noqa: BLE001 - rule fallback remains available
                logger.info("表格自然语言查询未启用 LLM：%s", llm_exc)
            result = natural_language_to_sql(
                table, body.question.strip(), completion=completion
            )
        else:
            result = query_table(table, limit=body.limit)
            result["method"] = "browse"
    except TableQueryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    result.update(
        {
            "document_id": record.id,
            "table_id": table_id,
            "source": record.source,
            "sheet": table.sheet_name,
            "citation": {
                "source": record.source,
                "table_id": table_id,
                "sheet": table.sheet_name,
                "bbox": __import__("json").loads(table.bbox_json) if table.bbox_json else None,
            },
        }
    )
    return result


__all__ = ["router"]
