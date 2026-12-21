"""Original-document storage with a transactional PostgreSQL mode.

The historical local mode keeps files under ``paths.raw_docs``.  Production
HA deployments set ``RAW_STORAGE_BACKEND=postgres`` so document bytes live in
the same PostgreSQL database as the ledger, chunks, FTS index and job rows.
Upload creates a ``pending`` blob; the ingestion transaction promotes it to
``active`` together with the vector/lexical rows and metadata.  A failed
ingestion therefore leaves the previous active document untouched.
"""
from __future__ import annotations

import hashlib
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, Optional

from sqlalchemy.orm import Session

from src.db.models import StoredDocumentBlob
from src.utils import get_logger

logger = get_logger("raw_storage")

POSTGRES_VALUES = {"postgres", "postgresql", "database", "db", "sql"}


def raw_storage_backend(cfg: Optional[Dict[str, Any]] = None) -> str:
    """Resolve the raw-document backend from env/config and normalize it."""
    configured = os.getenv("RAW_STORAGE_BACKEND", "").strip()
    if not configured:
        configured = str(((cfg or {}).get("raw_storage") or {}).get("backend") or "local")
    backend = configured.strip().lower()
    if backend in POSTGRES_VALUES:
        return "postgres"
    return "local"


def store_pending_blob(
    db: Session,
    *,
    user_id: str,
    kb_id: str,
    source: str,
    original_name: str,
    content: bytes,
    content_type: Optional[str] = None,
) -> str:
    """Add a pending blob to the caller's transaction and flush its id."""
    payload = bytes(content or b"")
    row = StoredDocumentBlob(
        user_id=str(user_id),
        kb_id=str(kb_id),
        source=str(source),
        original_name=str(original_name or source),
        content_type=content_type,
        sha256=hashlib.sha256(payload).hexdigest(),
        size_bytes=len(payload),
        content=payload,
        status="pending",
    )
    db.add(row)
    db.flush()
    return str(row.id)


def activate_blob(
    db: Session,
    blob_id: str,
    *,
    document_id: Optional[str] = None,
) -> Optional[StoredDocumentBlob]:
    """Promote one pending blob inside the caller's ingestion transaction."""
    if not blob_id:
        return None
    row = db.query(StoredDocumentBlob).filter(StoredDocumentBlob.id == blob_id).first()
    if row is None:
        raise RuntimeError(f"待激活的原始文件不存在: {blob_id}")
    (db.query(StoredDocumentBlob)
       .filter(
           StoredDocumentBlob.user_id == row.user_id,
           StoredDocumentBlob.kb_id == row.kb_id,
           StoredDocumentBlob.source == row.source,
           StoredDocumentBlob.status == "active",
           StoredDocumentBlob.id != row.id,
       )
       .update({StoredDocumentBlob.status: "superseded"}, synchronize_session=False))
    row.status = "active"
    row.document_id = document_id or row.document_id
    db.flush()
    return row


def get_blob(db: Session, blob_id: str) -> Optional[StoredDocumentBlob]:
    if not blob_id:
        return None
    return db.query(StoredDocumentBlob).filter(StoredDocumentBlob.id == blob_id).first()


def discard_pending_blob(blob_id: str, *, db: Optional[Session] = None) -> bool:
    """Delete a pending upload that never reached ingestion."""
    if not blob_id:
        return False
    owns = db is None
    if db is None:
        from src.db.database import SessionLocal

        db = SessionLocal()
    try:
        row = (
            db.query(StoredDocumentBlob)
            .filter(StoredDocumentBlob.id == blob_id)
            .first()
        )
        if row is None or row.status != "pending":
            return False
        db.delete(row)
        if owns:
            db.commit()
        else:
            db.flush()
        return True
    except Exception:
        if owns:
            db.rollback()
        raise
    finally:
        if owns:
            db.close()


def find_active_blob(
    db: Session,
    *,
    user_id: str,
    kb_id: str,
    source: str,
) -> Optional[StoredDocumentBlob]:
    return (
        db.query(StoredDocumentBlob)
        .filter(
            StoredDocumentBlob.user_id == str(user_id),
            StoredDocumentBlob.kb_id == str(kb_id),
            StoredDocumentBlob.source == str(source),
            StoredDocumentBlob.status == "active",
        )
        .order_by(StoredDocumentBlob.updated_at.desc())
        .first()
    )


def find_active_blob_bytes(
    db: Session,
    *,
    user_id: str,
    kb_id: str,
    source: str,
) -> Optional[tuple[bytes, StoredDocumentBlob]]:
    row = find_active_blob(db, user_id=user_id, kb_id=kb_id, source=source)
    if row is None:
        return None
    return bytes(row.content or b""), row


def mark_source_blobs_orphaned(
    db: Session,
    *,
    user_id: str,
    kb_id: str,
    source: str,
    purge: bool = False,
) -> int:
    query = db.query(StoredDocumentBlob).filter(
        StoredDocumentBlob.user_id == str(user_id),
        StoredDocumentBlob.kb_id == str(kb_id),
        StoredDocumentBlob.source == str(source),
    )
    if purge:
        count = query.delete(synchronize_session=False)
        return int(count or 0)
    count = query.filter(StoredDocumentBlob.status == "active").update(
        {StoredDocumentBlob.status: "orphaned"}, synchronize_session=False
    )
    return int(count or 0)


@contextmanager
def materialize_blob(
    content: bytes,
    filename: str,
    *,
    suffix: Optional[str] = None,
) -> Iterator[Path]:
    """Expose database bytes to path-based parsers in an isolated temp dir."""
    safe_name = Path(str(filename or "document")).name or "document"
    if suffix and not Path(safe_name).suffix:
        safe_name += suffix if suffix.startswith(".") else f".{suffix}"
    with tempfile.TemporaryDirectory(prefix="zhige-blob-") as temp_dir:
        path = Path(temp_dir) / safe_name
        path.write_bytes(content)
        yield path


__all__ = [
    "activate_blob",
    "discard_pending_blob",
    "find_active_blob",
    "find_active_blob_bytes",
    "get_blob",
    "mark_source_blobs_orphaned",
    "materialize_blob",
    "raw_storage_backend",
    "store_pending_blob",
]
