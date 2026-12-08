"""Administrator-facing plugin marketplace and approval routes."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from src.db.database import get_db
from src.db.models import User
from src.middleware.audit import AuditAction, get_audit_logger
from src.plugin_market import decide_plugin, installed_plugins
from src.team_auth import require_admin_user


router = APIRouter()


class PluginDecisionBody(BaseModel):
    manifest_checksum: str = Field(..., pattern="^[a-f0-9]{64}$")
    status: str = Field(..., pattern="^(approved|disabled|pending)$")


@router.get("/api/v1/admin/plugins", tags=["管理"])
def list_plugins(
    current_user: User = Depends(require_admin_user),
    db: Session = Depends(get_db),
) -> dict:
    del current_user
    return installed_plugins(db)


@router.post("/api/v1/admin/plugins/{plugin_id}/decision", tags=["管理"])
def set_plugin_decision(
    plugin_id: str,
    body: PluginDecisionBody,
    current_user: User = Depends(require_admin_user),
    db: Session = Depends(get_db),
) -> dict:
    try:
        result = decide_plugin(
            db,
            plugin_id=plugin_id,
            checksum=body.manifest_checksum,
            status=body.status,
            admin_id=current_user.id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        get_audit_logger().log(
            AuditAction.CONFIG_CHANGE,
            user_id=current_user.id,
            resource=f"plugin:{plugin_id}",
            details={
                "status": result["status"],
                "checksum": result["manifest_checksum"],
            },
            db=db,
        )
    except Exception:
        pass
    return result


__all__ = ["router"]
