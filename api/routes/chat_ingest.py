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
) -> None:
    """在向量事务回调中一次性提交台账与知识库统计。"""
    from src.kb_service import refresh_kb_stats

    db = SessionLocal()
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
    db = SessionLocal()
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
