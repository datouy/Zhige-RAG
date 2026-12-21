"""Document ledger, version, and incremental-index metadata helpers.

These helpers sit between the HTTP ingestion routes and the relational/vector
stores.  Keeping them here prevents route modules from becoming the shared
implementation layer and gives workers and connectors a stable import target.
"""
from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from src.db.database import SessionLocal
from src.db.models import DocumentAsset, DocumentRecord, DocumentTable
from src.utils import get_logger

logger = get_logger("api.routes.chat_ingest")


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
                **values,
                **governance_values,
            )
            db.add(record)
        else:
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
    *,
    db: Optional[Session] = None,
    strict_versions: bool = False,
) -> None:
    """登记台账/版本/资产/知识库统计，并在统一事务中激活原始文件 blob。

    ``db`` 由调用方传入时只 flush，不 commit/close，从而与向量写入共享
    同一次提交；未传入时保持本地 Chroma 兼容路径的独立事务语义。
    """
    from src.kb_service import refresh_kb_stats

    owns_session = db is None
    if db is None:
        db = SessionLocal()
    try:
        records = _register_documents(db, user_id, chunks, report)
        blob_ids_by_source = _activate_report_blobs(db, report, records)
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
                        sidecar: Dict[str, Any] = {
                            "tables": source_tables,
                            "images": source_images,
                        }
                        version_blob_id = blob_ids_by_source.get(source)
                        if not version_blob_id:
                            from src.raw_storage import find_active_blob

                            active_blob = find_active_blob(
                                db, user_id=user_id, kb_id=kb_id, source=source
                            )
                            if active_blob is not None:
                                version_blob_id = active_blob.id
                        if version_blob_id:
                            sidecar["raw_blob_id"] = version_blob_id
                        version, _created = create_version_snapshot(
                            db,
                            record=record,
                            chunks=source_chunks,
                            actor_id=actor_id,
                            change_note=change_note,
                            status="published",
                            sidecar=sidecar,
                        )
                        version_rows.append(version_summary(version))
                except Exception as version_exc:  # noqa: BLE001 - indexing remains usable
                    if strict_versions:
                        raise
                    logger.warning("文档版本快照写入失败（不影响索引）: %s", version_exc)
            report["versions"] = version_rows
        refresh_kb_stats(db, user_id, kb_id, commit=False)
        if owns_session:
            db.commit()
        else:
            db.flush()
    except Exception:
        if owns_session:
            db.rollback()
        raise
    finally:
        if owns_session:
            db.close()


def _report_blob_entries(report: Dict[str, Any]) -> List[tuple[str, str]]:
    """Return ``(blob_id, source_hint)`` pairs carried by a report."""
    entries: List[tuple[str, str]] = []
    seen: set[str] = set()
    raw_blob_id = str(report.get("raw_blob_id") or "").strip()
    if raw_blob_id and raw_blob_id not in seen:
        seen.add(raw_blob_id)
        entries.append((raw_blob_id, str(report.get("source") or "")))
    raw_blob_ids = report.get("raw_blob_ids")
    if isinstance(raw_blob_ids, dict):
        for source, blob_id in raw_blob_ids.items():
            value = str(blob_id or "").strip()
            if value and value not in seen:
                seen.add(value)
                entries.append((value, str(source or "")))
    return entries


def _raw_blob_ids_by_source(
    db: Session, report: Optional[Dict[str, Any]]
) -> Dict[str, str]:
    """Resolve source -> blob id without trusting client-supplied source hints."""
    mapping: Dict[str, str] = {}
    if not isinstance(report, dict):
        return mapping
    raw_blob_ids = report.get("raw_blob_ids")
    if isinstance(raw_blob_ids, dict):
        for source, blob_id in raw_blob_ids.items():
            value = str(blob_id or "").strip()
            if value:
                mapping[str(source)] = value
    single = str(report.get("raw_blob_id") or "").strip()
    if single:
        from src.raw_storage import get_blob

        blob = get_blob(db, single)
        if blob is not None:
            mapping.setdefault(blob.source, single)
    return mapping


def _activate_report_blobs(
    db: Session,
    report: Dict[str, Any],
    records: Optional[Dict[str, Any]] = None,
    *,
    user_id: Optional[str] = None,
    kb_id: Optional[str] = None,
) -> Dict[str, str]:
    """Activate every pending original uploaded for this ingestion report."""
    entries = _report_blob_entries(report or {})
    if not entries:
        return {}
    from src.raw_storage import activate_blob, get_blob

    activated: Dict[str, str] = {}
    for blob_id, _source_hint in entries:
        blob = get_blob(db, blob_id)
        if blob is None:
            raise RuntimeError(f"待激活的原始文件不存在: {blob_id}")
        if user_id is not None and str(blob.user_id) != str(user_id):
            raise RuntimeError("待激活的原始文件不属于当前用户")
        if kb_id is not None and str(blob.kb_id) != str(kb_id):
            raise RuntimeError("待激活的原始文件不属于当前知识库")
        record = records.get(blob.source) if records is not None else None
        if record is None and records is None:
            from src.db.models import DocumentRecord

            record = (
                db.query(DocumentRecord)
                .filter(
                    DocumentRecord.user_id == (user_id or blob.user_id),
                    DocumentRecord.kb_id == (kb_id or blob.kb_id),
                    DocumentRecord.source == blob.source,
                )
                .first()
            )
        if record is None:
            raise RuntimeError(
                f"入库结果未包含原始文件对应来源: {blob.source}"
            )
        if (
            str(record.user_id) != str(blob.user_id)
            or str(record.kb_id or "") != str(blob.kb_id)
            or str(record.source) != str(blob.source)
        ):
            raise RuntimeError("待激活的原始文件与文档记录归属不一致")
        activate_blob(db, blob_id, document_id=record.id)
        activated[blob.source] = blob_id
    return activated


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
    db = SessionLocal()
    staged: List[Dict[str, Any]] = []
    try:
        blob_ids_by_source = _raw_blob_ids_by_source(db, report)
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
                    "raw_blob_id": blob_ids_by_source.get(source),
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
    *,
    db: Optional[Session] = None,
) -> tuple[List[Any], List[str], Dict[str, int]]:
    """按来源比较现有 content_hash；读取失败时保守地全量重建。"""
    grouped = _group_chunks_by_source(chunks)
    if not grouped:
        return [], [], {"scanned": 0, "changed": 0, "unchanged": 0}

    sources = sorted(grouped)
    owns_session = db is None
    if db is None:
        db = SessionLocal()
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
        if not owns_session:
            # 统一事务里吞掉数据库错误会让 PostgreSQL 事务进入 aborted 状态，
            # 后续语句全部失败，因此必须把错误交给外层回滚。
            raise
        logger.warning("增量同步读取台账失败，改为全量写入: %s", exc)
        existing_hashes = {}
    finally:
        if owns_session:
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
    *,
    db: Optional[Session] = None,
) -> None:
    """Carry UI-managed governance fields onto newly embedded source chunks."""
    if not chunks or not sources:
        return
    owns_session = db is None
    if db is None:
        db = SessionLocal()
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
        if owns_session:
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
    """只重嵌内容确实变化的来源，并在统一存储中一次事务提交。"""
    from src.ingest_transaction import is_unified_store

    if is_unified_store(store):
        db = store.session_factory()
        try:
            with db.begin():
                all_sources = sorted(_group_chunks_by_source(chunks))
                lock_sources = getattr(store, "lock_sources", None)
                if callable(lock_sources):
                    lock_sources(db, all_sources)
                changed_chunks, changed_sources, summary = _partition_changed_sources(
                    user_id, kb_id, chunks, db=db
                )
                report["incremental"] = summary
                if not changed_sources:
                    # 内容未变化时，新上传的原文仍应在同一事务中成为 active，
                    # 让旧 blob 变为 superseded。
                    _activate_report_blobs(
                        db, report, user_id=user_id, kb_id=kb_id
                    )
                    return 0, summary
                _preserve_existing_governance(
                    user_id,
                    kb_id,
                    changed_chunks,
                    changed_sources,
                    db=db,
                )
                inserted = store.replace_chunks_for_sources(
                    changed_chunks, changed_sources, session=db
                )
                _commit_ingestion_metadata(
                    user_id,
                    changed_chunks,
                    report,
                    kb_id,
                    db=db,
                    strict_versions=True,
                )
            return int(inserted), summary
        finally:
            db.close()

    changed_chunks, changed_sources, summary = _partition_changed_sources(
        user_id, kb_id, chunks
    )
    report["incremental"] = summary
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
