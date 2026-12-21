"""Connector persistence, secret handling and ingestion orchestration."""
from __future__ import annotations

import json
import hashlib
import hmac
import re
import secrets
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

from sqlalchemy.orm import Session

from src.data_quality import run_data_pipeline
from src.db.database import SessionLocal
from src.db.models import ACLTemplate, DocumentRecord, SourceConnector
from src.document_meta import enrich_file
from src.factories import TenantAwareFactory
from src.secret_crypto import decrypt_secret, encrypt_secret
from src.utils import ensure_dir, get_logger, resolve_path

from .confluence import ConfluenceConnector
from .feishu import FeishuConnector
from .github import GitHubConnector
from .s3 import S3Connector


logger = get_logger("connectors")
_SENSITIVE_RE = re.compile(r"token|secret|password|api[_-]?key|credential", re.IGNORECASE)


CONNECTOR_TYPES = {
    "github": GitHubConnector,
    "s3": S3Connector,
    "feishu": FeishuConnector,
    "confluence": ConfluenceConnector,
}


def build_connector(kind: str, config: Dict[str, Any]):
    connector_type = CONNECTOR_TYPES.get(str(kind or "").lower())
    if connector_type is None:
        raise ValueError("不支持的数据源类型")
    return connector_type(config)


def encrypt_config(config: Dict[str, Any]) -> str:
    serialized = json.dumps(config or {}, ensure_ascii=False, separators=(",", ":"))
    if len(serialized.encode("utf-8")) > 256 * 1024:
        raise ValueError("连接器配置超过 256KB 上限")
    encrypted = encrypt_secret(serialized)
    if encrypted is None:
        raise RuntimeError("无法安全加密连接器凭据")
    return encrypted


def decrypt_config(connector: SourceConnector) -> Dict[str, Any]:
    raw = decrypt_secret(connector.config_ciphertext or "")
    try:
        value = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("连接器配置无法解析") from exc
    if not isinstance(value, dict):
        raise ValueError("连接器配置必须是对象")
    return value


def redact_config(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: "***" if _SENSITIVE_RE.search(str(key)) and not isinstance(item, (dict, list)) else redact_config(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_config(item) for item in value]
    return value


def merge_redacted_config(existing: Any, update: Any) -> Any:
    """Keep existing secrets when an API client submits redacted ``***`` values."""
    if isinstance(existing, dict) and isinstance(update, dict):
        merged = dict(existing)
        for key, value in update.items():
            if value == "***":
                continue
            merged[key] = merge_redacted_config(existing.get(key), value)
        return merged
    if isinstance(existing, list) and isinstance(update, list):
        return update
    return update


def public_connector(connector: SourceConnector, include_config: bool = False) -> Dict[str, Any]:
    data = {
        "id": connector.id,
        "kb_id": connector.kb_id,
        "kind": connector.kind,
        "name": connector.name,
        "enabled": bool(connector.enabled),
        "sync_status": connector.sync_status,
        "last_synced_at": connector.last_synced_at.isoformat() if connector.last_synced_at else None,
        "last_error": connector.last_error,
        "webhook_enabled": bool(connector.webhook_secret_ciphertext),
        "webhook_url": f"/api/v1/connectors/webhooks/{connector.id}",
        "webhook_last_received_at": connector.webhook_last_received_at.isoformat()
        if connector.webhook_last_received_at
        else None,
        "webhook_received_count": int(connector.webhook_received_count or 0),
        "created_at": connector.created_at.isoformat() if connector.created_at else None,
        "updated_at": connector.updated_at.isoformat() if connector.updated_at else None,
    }
    if include_config:
        try:
            data["config"] = redact_config(decrypt_config(connector))
        except Exception:
            data["config"] = {}
    return data


def rotate_webhook_secret(connector: SourceConnector) -> str:
    """Generate and encrypt a shared webhook secret, returning it once."""
    secret = secrets.token_urlsafe(32)
    ciphertext = encrypt_secret(secret)
    if ciphertext is None:
        raise RuntimeError("无法安全加密 Webhook 密钥")
    connector.webhook_secret_ciphertext = ciphertext
    return secret


def verify_connector_webhook(
    connector: SourceConnector,
    *,
    body: bytes,
    shared_secret: str = "",
    github_signature: str = "",
) -> bool:
    """Verify the generic shared header or GitHub's HMAC-SHA256 signature."""
    plaintext = decrypt_secret(connector.webhook_secret_ciphertext or "")
    if not plaintext:
        return False
    if shared_secret and hmac.compare_digest(plaintext, shared_secret):
        return True
    if github_signature.startswith("sha256="):
        expected = "sha256=" + hmac.new(
            plaintext.encode("utf-8"), body, hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(expected, github_signature)
    return False


def _parse_state(connector: SourceConnector) -> Dict[str, Any]:
    try:
        value = json.loads(connector.state_json or "{}")
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        return {}


def prepare_connector_reset(connector: SourceConnector) -> None:
    """Remember old indexed sources before a connector config replacement."""
    state = _parse_state(connector)
    files = state.get("files") if isinstance(state.get("files"), dict) else {}
    sources = sorted(
        {
            str(item.get("source") or "")
            for item in files.values()
            if isinstance(item, dict) and item.get("source")
        }
    )
    connector.state_json = json.dumps(
        {"pending_deleted": sources}, ensure_ascii=False, separators=(",", ":")
    )


def sync_connector_by_id(
    connector_id: str,
    cfg: Dict[str, Any],
    *,
    force: bool = False,
) -> Dict[str, Any]:
    """Run one connector in its own DB session so it is threadpool-safe."""
    db: Session = SessionLocal()
    try:
        connector = db.query(SourceConnector).filter(SourceConnector.id == connector_id).first()
        if connector is None:
            raise ValueError("连接器不存在")
        connector.sync_status = "syncing"
        connector.last_error = None
        db.commit()
        try:
            result = _sync_connector(db, connector, cfg, force=force)
            connector.sync_status = "idle"
            connector.last_synced_at = datetime.utcnow()
            connector.last_error = None
            db.commit()
            return result
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            connector = db.query(SourceConnector).filter(SourceConnector.id == connector_id).first()
            if connector is not None:
                connector.sync_status = "failed"
                connector.last_error = str(exc)[:2000]
                db.commit()
            raise
    finally:
        db.close()


def _sync_connector(
    db: Session,
    connector: SourceConnector,
    cfg: Dict[str, Any],
    *,
    force: bool,
) -> Dict[str, Any]:
    from api.deps import get_splitter

    config = decrypt_config(connector)
    acl_policy = None
    template_id = str(config.get("acl_template_id") or "").strip()
    if template_id:
        template = (
            db.query(ACLTemplate)
            .filter(ACLTemplate.id == template_id, ACLTemplate.kb_id == connector.kb_id)
            .first()
        )
        if template is None:
            raise ValueError("连接器引用的 ACL 模板不存在")
        acl_policy = {
            "id": template.id,
            "name": template.name,
            "acl": template.acl,
            "department": template.department or "",
        }
    adapter = build_connector(connector.kind, config)
    previous_state = _parse_state(connector)
    batch = adapter.sync(previous_state, force=force)
    pending_deleted = {
        str(item) for item in previous_state.get("pending_deleted") or [] if str(item)
    }
    current_state_files = batch.state.get("files") if isinstance(batch.state.get("files"), dict) else {}
    current_state_sources = {
        str(item.get("source") or "")
        for item in current_state_files.values()
        if isinstance(item, dict) and item.get("source")
    }
    batch.deleted_sources = sorted(
        set(batch.deleted_sources) | (pending_deleted - current_state_sources)
    )
    kb = connector.kb_id

    from contextlib import nullcontext

    from src.raw_storage import (
        materialize_blob,
        raw_storage_backend,
        store_pending_blob,
    )

    shared_raw = raw_storage_backend(cfg) == "postgres"
    workspace = None
    if not shared_raw:
        raw_root = resolve_path(cfg.get("paths", {}).get("raw_docs", "data/raw"))
        workspace = (
            raw_root / connector.user_id[:8] / "connectors" / connector.id
        ).resolve()
        root_resolved = raw_root.resolve()
        if not workspace.is_relative_to(root_resolved):
            raise ValueError("连接器工作目录不合法")
        ensure_dir(workspace)

    docs = []
    parsed_sources = set()
    raw_blob_payloads: Dict[str, tuple[bytes, str]] = {}
    for remote in batch.changed:
        if shared_raw:
            parse_ctx = materialize_blob(remote.content, remote.source)
        else:
            assert workspace is not None
            target = (workspace / remote.source).resolve()
            if not target.is_relative_to(workspace):
                raise ValueError(f"连接器来源文件不合法：{remote.source}")
            target.write_bytes(remote.content)
            parse_ctx = nullcontext(target)
        loader_cfg = cfg.get("document_loader", {}) or {}
        with parse_ctx as parse_path:
            parsed = enrich_file(
                parse_path,
                default_acl=(
                    acl_policy["acl"]
                    if acl_policy
                    else (cfg.get("data_quality", {}) or {}).get("default_acl", "*")
                ),
                ocr_cfg=loader_cfg.get("ocr") or {},
                xiaomi_cfg=loader_cfg.get("xiaomi") or {},
                vision_cfg=loader_cfg.get("vision") or {},
            )
            if acl_policy:
                from src.acl import apply_acl_template

                apply_acl_template(parsed, acl_policy)
        for doc in parsed:
            doc.metadata["source"] = remote.source
            doc.metadata["title"] = remote.title or doc.metadata.get("title") or remote.source
            doc.metadata["kb_id"] = kb
            doc.metadata["connector_id"] = connector.id
            doc.metadata["connector_kind"] = connector.kind
            doc.metadata["remote_id"] = remote.remote_id
            if remote.modified_at:
                doc.metadata["updated_at"] = remote.modified_at
        docs.extend(parsed)
        if parsed:
            parsed_sources.add(remote.source)
            if shared_raw:
                raw_blob_payloads[remote.source] = (
                    remote.content,
                    remote.title or remote.source,
                )

    missing_sources = {
        remote.source for remote in batch.changed if remote.source not in parsed_sources
    }
    if missing_sources:
        raise RuntimeError(
            "以下连接器文件解析失败：" + "、".join(sorted(missing_sources)[:5])
        )

    chunks: List[Any] = []
    report: Dict[str, Any] = {}
    if docs:
        chunks, report = run_data_pipeline(docs, cfg, get_splitter(cfg))
        if acl_policy:
            from src.acl import apply_acl_template

            apply_acl_template(chunks, acl_policy)
        for chunk in chunks:
            chunk.metadata["kb_id"] = kb
            chunk.metadata["connector_id"] = connector.id
            chunk.metadata["connector_kind"] = connector.kind
        if shared_raw and raw_blob_payloads and chunks:
            # Bytes live in PostgreSQL and are promoted in the same
            # transaction as the chunks/ledger/connector state below. Only
            # sources that produced searchable chunks need an active blob.
            chunk_sources = {
                str(chunk.metadata.get("source") or "") for chunk in chunks
            }
            report["raw_blob_ids"] = {
                source: store_pending_blob(
                    db,
                    user_id=connector.user_id,
                    kb_id=kb,
                    source=source,
                    original_name=raw_blob_payloads[source][1],
                    content=raw_blob_payloads[source][0],
                )
                for source in sorted(chunk_sources)
                if source in raw_blob_payloads
            }
    elif batch.changed:
        raise RuntimeError("连接器发现变更，但解析后没有可索引内容")

    from src.kb_service import refresh_kb_stats
    from src.db.models import KnowledgeBase

    kb_row = db.query(KnowledgeBase).filter(KnowledgeBase.id == kb).first()
    if kb_row is None:
        raise ValueError("连接器目标知识库不存在")
    store = TenantAwareFactory.get_chroma_store_by_name(kb_row.collection_name, cfg)

    inserted = 0
    if chunks:
        sources = sorted({str(chunk.metadata.get("source") or "") for chunk in chunks})

        from api.routes.chat_ingest import _commit_ingestion_metadata
        from src.ingest_transaction import replace_chunks_with_callback

        inserted = replace_chunks_with_callback(
            store,
            chunks,
            sources,
            metadata_writer=lambda tx_db: _commit_ingestion_metadata(
                connector.user_id,
                chunks,
                report,
                kb,
                db=tx_db,
                strict_versions=True,
            ),
            session=db,
        )

    deleted = 0
    from src.ingest_transaction import is_unified_store
    from src.raw_storage import mark_source_blobs_orphaned

    unified = is_unified_store(store)
    for source in batch.deleted_sources:
        if unified:
            deleted += int(
                store.delete_by_metadata({"source": source}, session=db) or 0
            )
        else:
            deleted += int(store.delete_by_metadata({"source": source}) or 0)
        db.query(DocumentRecord).filter(
            DocumentRecord.user_id == connector.user_id,
            DocumentRecord.kb_id == kb,
            DocumentRecord.source == source,
        ).delete(synchronize_session=False)
        mark_source_blobs_orphaned(
            db,
            user_id=connector.user_id,
            kb_id=kb,
            source=source,
            purge=True,
        )
        if workspace is not None:
            raw_path = (workspace / Path(source).name).resolve()
            if raw_path.is_relative_to(workspace) and raw_path.is_file():
                raw_path.unlink()
    refresh_kb_stats(db, connector.user_id, kb, commit=False)
    connector.state_json = json.dumps(batch.state, ensure_ascii=False, separators=(",", ":"))
    db.commit()

    try:
        from api.deps import invalidate_runtime_cache_without_loading

        invalidate_runtime_cache_without_loading(
            {"id": kb, "collection_name": kb_row.collection_name}
        )
    except Exception:
        logger.debug("连接器同步后缓存失效失败", exc_info=True)
    return {
        "changed": len(batch.changed),
        "inserted": int(inserted),
        "deleted_chunks": deleted,
        "deleted_sources": len(batch.deleted_sources),
        "skipped": batch.skipped,
        "documents": len(docs),
        "chunks": len(chunks),
    }
