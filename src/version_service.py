"""Document version snapshots, chunk diffs and publication state.

The legacy ``scripts/version_manager.py`` keeps filesystem copies for the CLI.
This service is the authoritative application layer: versions are scoped to a
knowledge base, protected by the same access checks as documents, and can be
restored without requiring the original upload to still exist.
"""
from __future__ import annotations

import difflib
import hashlib
import json
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy.orm import Session

from src.db.models import DocumentRecord, DocumentVersion
from src.text_splitter import Chunk
from src.utils import get_logger

logger = get_logger("version_service")

VERSION_STATUSES = {"published", "pending_review", "rejected"}


class VersionError(ValueError):
    """A user-facing version operation error."""


def _json_default(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (set, tuple)):
        return list(value)
    return str(value)


def serialize_chunks(chunks: Iterable[Any]) -> str:
    """Serialize retrieval chunks into a stable JSON snapshot."""
    rows: List[Dict[str, Any]] = []
    for chunk in chunks:
        rows.append(
            {
                "index": int(getattr(chunk, "index", len(rows)) or 0),
                "text": str(getattr(chunk, "text", "") or ""),
                "metadata": dict(getattr(chunk, "metadata", {}) or {}),
            }
        )
    return json.dumps(rows, ensure_ascii=False, default=_json_default)


def deserialize_chunks(payload: str) -> List[Chunk]:
    """Restore chunks from a snapshot without trusting stored field types."""
    try:
        rows = json.loads(payload or "[]")
    except (TypeError, ValueError) as exc:
        raise VersionError("版本分块数据损坏，无法恢复") from exc
    if not isinstance(rows, list):
        raise VersionError("版本分块数据格式错误")
    chunks: List[Chunk] = []
    for position, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        metadata = row.get("metadata")
        chunks.append(
            Chunk(
                text=str(row.get("text") or ""),
                index=int(row.get("index", position) or 0),
                metadata=dict(metadata) if isinstance(metadata, dict) else {},
            )
        )
    return chunks


def content_hash_for_chunks(chunks: Iterable[Any]) -> str:
    digest = hashlib.sha256()
    for chunk in chunks:
        digest.update(str(getattr(chunk, "text", "") or "").encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()


def _normalise_chunk_text(value: Any) -> str:
    return "\n".join(line.strip() for line in str(value or "").splitlines()).strip()


def compute_chunk_diff(old_chunks: List[Dict[str, Any]], new_chunks: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Return a bounded, review-friendly chunk diff.

    Python's SequenceMatcher finds inserted/deleted runs. Replace runs are then
    paired in order and reclassified as modified/added/removed when the text is
    unrelated. This avoids a noisy delete+insert pair for a one-line edit.
    """
    old_texts = [_normalise_chunk_text(item.get("text")) for item in old_chunks]
    new_texts = [_normalise_chunk_text(item.get("text")) for item in new_chunks]
    matcher = difflib.SequenceMatcher(None, old_texts, new_texts, autojunk=False)
    changes: List[Dict[str, Any]] = []
    added = removed = modified = unchanged = 0

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            unchanged += i2 - i1
            continue
        if tag == "delete":
            for idx in range(i1, i2):
                changes.append(
                    {
                        "type": "removed",
                        "chunk_index": old_chunks[idx].get("index", idx),
                        "from_text": old_texts[idx],
                        "metadata": old_chunks[idx].get("metadata", {}),
                    }
                )
                removed += 1
            continue
        if tag == "insert":
            for idx in range(j1, j2):
                changes.append(
                    {
                        "type": "added",
                        "chunk_index": new_chunks[idx].get("index", idx),
                        "to_text": new_texts[idx],
                        "metadata": new_chunks[idx].get("metadata", {}),
                    }
                )
                added += 1
            continue

        old_len, new_len = i2 - i1, j2 - j1
        paired = min(old_len, new_len)
        for offset in range(paired):
            old_idx, new_idx = i1 + offset, j1 + offset
            ratio = difflib.SequenceMatcher(
                None, old_texts[old_idx], new_texts[new_idx], autojunk=False
            ).ratio()
            changes.append(
                {
                    "type": "modified",
                    "chunk_index": new_chunks[new_idx].get("index", new_idx),
                    "from_index": old_chunks[old_idx].get("index", old_idx),
                    "from_text": old_texts[old_idx],
                    "to_text": new_texts[new_idx],
                    "similarity": round(ratio, 3),
                    "metadata": new_chunks[new_idx].get("metadata", {}),
                }
            )
            modified += 1
        for old_idx in range(i1 + paired, i2):
            changes.append(
                {
                    "type": "removed",
                    "chunk_index": old_chunks[old_idx].get("index", old_idx),
                    "from_text": old_texts[old_idx],
                    "metadata": old_chunks[old_idx].get("metadata", {}),
                }
            )
            removed += 1
        for new_idx in range(j1 + paired, j2):
            changes.append(
                {
                    "type": "added",
                    "chunk_index": new_chunks[new_idx].get("index", new_idx),
                    "to_text": new_texts[new_idx],
                    "metadata": new_chunks[new_idx].get("metadata", {}),
                }
            )
            added += 1

    base = max(len(old_chunks), len(new_chunks), 1)
    changed_ratio = round((added + removed + modified) / base, 4)
    return {
        "summary": {
            "added": added,
            "removed": removed,
            "modified": modified,
            "unchanged": unchanged,
            "changed_ratio": changed_ratio,
            "risk": "high" if changed_ratio >= 0.35 else "medium" if changed_ratio >= 0.12 else "low",
        },
        "changes": changes,
    }


def _as_chunk_dicts(chunks: Iterable[Any]) -> List[Dict[str, Any]]:
    return json.loads(serialize_chunks(chunks))


def _load_chunks(version: DocumentVersion) -> List[Dict[str, Any]]:
    try:
        data = json.loads(version.chunks_json or "[]")
    except (TypeError, ValueError):
        return []
    return data if isinstance(data, list) else []


def _next_version_no(db: Session, document_id: str) -> int:
    latest = (
        db.query(DocumentVersion.version_no)
        .filter(DocumentVersion.document_id == document_id)
        .order_by(DocumentVersion.version_no.desc())
        .first()
    )
    return int(latest[0] + 1) if latest else 1


def _latest_comparable_version(db: Session, document_id: str) -> Optional[DocumentVersion]:
    return (
        db.query(DocumentVersion)
        .filter(
            DocumentVersion.document_id == document_id,
            DocumentVersion.status.in_(["published", "pending_review"]),
        )
        .order_by(DocumentVersion.version_no.desc())
        .first()
    )


def create_version_snapshot(
    db: Session,
    *,
    record: DocumentRecord,
    chunks: Iterable[Any],
    actor_id: Optional[str],
    change_note: str = "",
    status: str = "published",
    parent_version_id: Optional[str] = None,
    force_new: bool = False,
    sidecar: Optional[Dict[str, Any]] = None,
) -> tuple[DocumentVersion, bool]:
    """Create a version row and return ``(version, created)``.

    Duplicate content is deduplicated unless the caller explicitly restores a
    prior version. Publication updates the document's current-version pointer;
    pending versions intentionally leave production retrieval unchanged.
    """
    if status not in VERSION_STATUSES:
        raise VersionError(f"未知版本状态：{status}")
    chunk_list = list(chunks)
    if not chunk_list:
        raise VersionError("版本快照不能为空")

    doc_hash = content_hash_for_chunks(chunk_list)
    latest = _latest_comparable_version(db, record.id)
    if not force_new and latest is not None and latest.doc_hash == doc_hash and status != "rejected":
        if status == "published" and latest.status == "published":
            record.current_version_id = latest.id
            return latest, False
        if status == "pending_review" and latest.status == "pending_review":
            return latest, False

    old_chunks = _load_chunks(latest) if latest is not None else []
    new_chunks = _as_chunk_dicts(chunk_list)
    diff = compute_chunk_diff(old_chunks, new_chunks)
    if latest is None:
        diff["summary"]["risk"] = "low"
    version = DocumentVersion(
        user_id=record.user_id,
        kb_id=str(record.kb_id or ""),
        document_id=record.id,
        source=record.source,
        version_no=_next_version_no(db, record.id),
        doc_hash=doc_hash,
        status=status,
        change_note=(change_note or "").strip()[:4000] or "文档内容更新",
        created_by=actor_id,
        parent_version_id=parent_version_id or (latest.id if latest is not None else None),
        summary_json=json.dumps(diff["summary"], ensure_ascii=False),
        chunks_json=serialize_chunks(chunk_list),
        sidecar_json=json.dumps(sidecar or {}, ensure_ascii=False, default=_json_default),
        published_at=datetime.utcnow() if status == "published" else None,
    )
    db.add(version)
    db.flush()
    if status == "published":
        record.current_version_id = version.id
    return version, True


def list_document_versions(db: Session, record: DocumentRecord) -> List[DocumentVersion]:
    return (
        db.query(DocumentVersion)
        .filter(DocumentVersion.document_id == record.id)
        .order_by(DocumentVersion.version_no.desc())
        .all()
    )


def get_document_version(db: Session, record: DocumentRecord, version_id: str) -> DocumentVersion:
    version = (
        db.query(DocumentVersion)
        .filter(
            DocumentVersion.id == version_id,
            DocumentVersion.document_id == record.id,
            DocumentVersion.kb_id == str(record.kb_id or ""),
        )
        .first()
    )
    if version is None:
        raise VersionError("版本不存在或无权访问")
    return version


def version_diff(
    db: Session,
    record: DocumentRecord,
    from_version_id: str,
    to_version_id: Optional[str] = None,
) -> Dict[str, Any]:
    old = get_document_version(db, record, from_version_id)
    if to_version_id:
        new = get_document_version(db, record, to_version_id)
    else:
        current = (
            db.query(DocumentVersion)
            .filter(
                DocumentVersion.id == record.current_version_id,
                DocumentVersion.document_id == record.id,
            )
            .first()
        )
        if current is None:
            latest = _latest_comparable_version(db, record.id)
            if latest is None or latest.id == old.id:
                raise VersionError("没有可对比的后续版本")
            current = latest
        new = current
    result = compute_chunk_diff(_load_chunks(old), _load_chunks(new))
    return {
        "document_id": record.id,
        "source": record.source,
        "from": version_summary(old, include_chunks=False),
        "to": version_summary(new, include_chunks=False),
        **result,
    }


def version_summary(version: DocumentVersion, *, include_chunks: bool = False) -> Dict[str, Any]:
    try:
        summary = json.loads(version.summary_json or "{}")
    except (TypeError, ValueError):
        summary = {}
    result = {
        "id": version.id,
        "version_no": int(version.version_no),
        "version": f"v{version.version_no}",
        "document_id": version.document_id,
        "source": version.source,
        "status": version.status,
        "doc_hash": version.doc_hash,
        "change_note": version.change_note,
        "created_by": version.created_by,
        "reviewer_id": version.reviewer_id,
        "reviewed_at": version.reviewed_at.isoformat() if version.reviewed_at else None,
        "parent_version_id": version.parent_version_id,
        "summary": summary,
        "created_at": version.created_at.isoformat() if version.created_at else None,
        "published_at": version.published_at.isoformat() if version.published_at else None,
        "is_current": version.status == "published",
    }
    if include_chunks:
        result["chunks"] = _load_chunks(version)
    return result


__all__ = [
    "VERSION_STATUSES",
    "VersionError",
    "compute_chunk_diff",
    "content_hash_for_chunks",
    "create_version_snapshot",
    "deserialize_chunks",
    "get_document_version",
    "list_document_versions",
    "serialize_chunks",
    "version_diff",
    "version_summary",
]
