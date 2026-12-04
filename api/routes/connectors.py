"""Incremental source connector management and sync routes."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from api.deps import get_runtime_config
from src.connectors.service import (
    CONNECTOR_TYPES,
    build_connector,
    decrypt_config,
    encrypt_config,
    merge_redacted_config,
    prepare_connector_reset,
    public_connector,
    rotate_webhook_secret,
    sync_connector_by_id,
    verify_connector_webhook,
)
from src.db.database import get_db
from src.db.models import ACLTemplate, SourceConnector, User
from src.extensions import list_connector_types
from src.kb_service import KBError, get_accessible_kb
from src.middleware.identity import get_current_user
from src.middleware.audit import AuditAction, get_audit_logger
from src.team_auth import require_editor


router = APIRouter()


class ConnectorCreateBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    kind: str = Field(..., min_length=1, max_length=64, pattern="^[A-Za-z0-9_-]+$")
    kb_id: str
    config: Dict[str, Any]
    enabled: bool = True


class ConnectorUpdateBody(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=80)
    config: Optional[Dict[str, Any]] = None
    enabled: Optional[bool] = None


class ConnectorSyncBody(BaseModel):
    force: bool = False


def _owned_connector(db: Session, user: User, connector_id: str) -> SourceConnector:
    connector = (
        db.query(SourceConnector)
        .filter(
            SourceConnector.id == connector_id,
            SourceConnector.user_id == user.id,
        )
        .first()
    )
    if connector is None:
        raise HTTPException(status_code=404, detail="连接器不存在")
    return connector


def _validate_acl_template_ref(db: Session, kb_id: str, config: Dict[str, Any]) -> None:
    template_id = str(config.get("acl_template_id") or "").strip()
    if not template_id:
        return
    exists = (
        db.query(ACLTemplate.id)
        .filter(ACLTemplate.id == template_id, ACLTemplate.kb_id == kb_id)
        .first()
    )
    if exists is None:
        raise HTTPException(status_code=422, detail="连接器引用的 ACL 模板不存在")


def _audit(
    action: AuditAction,
    user: User,
    connector: SourceConnector,
    details: Dict[str, Any],
    db: Optional[Session] = None,
) -> None:
    try:
        get_audit_logger().log(
            action,
            user_id=user.id,
            resource=connector.id,
            details={"kind": connector.kind, "kb_id": connector.kb_id, **details},
            db=db,
        )
    except Exception:
        pass


@router.get("/api/v1/connectors", tags=["增量数据源"])
def list_connectors(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    rows = (
        db.query(SourceConnector)
        .filter(SourceConnector.user_id == current_user.id)
        .order_by(SourceConnector.updated_at.desc())
        .all()
    )
    return {
        "connectors": [public_connector(row, include_config=True) for row in rows],
        "supported_types": [item.name for item in list_connector_types()] or sorted(CONNECTOR_TYPES),
        "total": len(rows),
    }


@router.post("/api/v1/connectors", status_code=201, tags=["增量数据源"])
def create_connector(
    body: ConnectorCreateBody,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    try:
        get_accessible_kb(db, current_user, body.kb_id, "editor")
        build_connector(body.kind, body.config)
        _validate_acl_template_ref(db, body.kb_id, body.config)
        encrypted = encrypt_config(body.config)
    except KBError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    connector = SourceConnector(
        user_id=current_user.id,
        kb_id=body.kb_id,
        kind=body.kind,
        name=body.name.strip(),
        config_ciphertext=encrypted,
        state_json="{}",
        enabled=body.enabled,
        sync_status="idle",
    )
    webhook_secret = rotate_webhook_secret(connector)
    db.add(connector)
    try:
        db.commit()
        db.refresh(connector)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="连接器名称已存在") from exc
    _audit(
        AuditAction.CONNECTOR_CREATE,
        current_user,
        connector,
        {"name": connector.name},
        db=db,
    )
    return {
        **public_connector(connector, include_config=True),
        "webhook_secret": webhook_secret,
        "webhook_secret_notice": "密钥只在创建或轮换时显示一次，请保存到数据源平台。",
    }


@router.post("/api/v1/connectors/{connector_id}/webhook/rotate", tags=["增量数据源"])
def rotate_connector_webhook(
    connector_id: str,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    connector = _owned_connector(db, current_user, connector_id)
    secret = rotate_webhook_secret(connector)
    db.commit()
    db.refresh(connector)
    _audit(
        AuditAction.CONNECTOR_UPDATE,
        current_user,
        connector,
        {"operation": "rotate_webhook_secret"},
        db=db,
    )
    return {
        **public_connector(connector, include_config=True),
        "webhook_secret": secret,
        "webhook_secret_notice": "旧密钥已失效；新密钥只显示一次。",
    }


def _run_webhook_sync(connector_id: str) -> None:
    try:
        sync_connector_by_id(connector_id, get_runtime_config(), force=False)
    except Exception as exc:  # noqa: BLE001 - webhook request has already returned
        from src.utils import get_logger

        get_logger("connectors.webhook").warning(
            "Webhook 触发的连接器同步失败 id=%s: %s", connector_id, exc
        )


@router.post("/api/v1/connectors/webhooks/{connector_id}", status_code=202, tags=["增量数据源"])
async def receive_connector_webhook(
    connector_id: str,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    x_zhige_webhook_secret: str = Header("", alias="X-Zhige-Webhook-Secret"),
    x_hub_signature_256: str = Header("", alias="X-Hub-Signature-256"),
) -> Dict[str, Any]:
    """Queue a sync after a shared-secret or GitHub HMAC webhook check."""
    body = await request.body()
    connector = db.query(SourceConnector).filter(SourceConnector.id == connector_id).first()
    if connector is None:
        raise HTTPException(status_code=404, detail="连接器不存在")
    if not connector.enabled:
        raise HTTPException(status_code=409, detail="连接器已停用")
    if not verify_connector_webhook(
        connector,
        body=body,
        shared_secret=x_zhige_webhook_secret,
        github_signature=x_hub_signature_256,
    ):
        raise HTTPException(status_code=403, detail="Webhook 签名无效")

    claimed = (
        db.query(SourceConnector)
        .filter(
            SourceConnector.id == connector_id,
            SourceConnector.enabled.is_(True),
            SourceConnector.sync_status != "syncing",
        )
        .update(
            {
                SourceConnector.sync_status: "syncing",
                SourceConnector.webhook_last_received_at: datetime.utcnow(),
                SourceConnector.webhook_received_count: SourceConnector.webhook_received_count + 1,
            },
            synchronize_session=False,
        )
    )
    if claimed == 0:
        db.rollback()
        raise HTTPException(status_code=409, detail="连接器正在同步，已忽略重复触发")
    db.commit()
    background_tasks.add_task(_run_webhook_sync, connector_id)
    return {"status": "queued", "connector_id": connector_id}


@router.patch("/api/v1/connectors/{connector_id}", tags=["增量数据源"])
def update_connector(
    connector_id: str,
    body: ConnectorUpdateBody,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    connector = _owned_connector(db, current_user, connector_id)
    if body.name is not None:
        connector.name = body.name.strip()
    if body.config is not None:
        try:
            config = merge_redacted_config(decrypt_config(connector), body.config)
            build_connector(connector.kind, config)
            _validate_acl_template_ref(db, connector.kb_id, config)
            connector.config_ciphertext = encrypt_config(config)
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        prepare_connector_reset(connector)
    if body.enabled is not None:
        connector.enabled = body.enabled
    try:
        db.commit()
        db.refresh(connector)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="连接器名称已存在") from exc
    _audit(
        AuditAction.CONNECTOR_UPDATE,
        current_user,
        connector,
        {"name": connector.name},
        db=db,
    )
    return public_connector(connector, include_config=True)


@router.delete("/api/v1/connectors/{connector_id}", tags=["增量数据源"])
def delete_connector(
    connector_id: str,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    connector = _owned_connector(db, current_user, connector_id)
    details = {"kind": connector.kind, "kb_id": connector.kb_id}
    db.delete(connector)
    db.commit()
    try:
        get_audit_logger().log(
            AuditAction.CONNECTOR_DELETE,
            user_id=current_user.id,
            resource=connector_id,
            details=details,
            db=db,
        )
    except Exception:
        pass
    return {"deleted": connector_id}


@router.post("/api/v1/connectors/{connector_id}/sync", tags=["增量数据源"])
async def sync_connector(
    connector_id: str,
    body: ConnectorSyncBody,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    connector = _owned_connector(db, current_user, connector_id)
    if not connector.enabled:
        raise HTTPException(status_code=409, detail="连接器已停用")
    try:
        result = await run_in_threadpool(
            sync_connector_by_id,
            connector.id,
            get_runtime_config(),
            force=body.force,
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"数据源同步失败：{exc}") from exc
    refreshed = _owned_connector(db, current_user, connector_id)
    _audit(AuditAction.CONNECTOR_SYNC, current_user, refreshed, dict(result), db=db)
    return {**result, "connector": public_connector(refreshed, include_config=True)}
