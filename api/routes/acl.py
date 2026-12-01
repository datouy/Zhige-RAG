"""Knowledge-base ACL template management."""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from src.acl import normalize_acl
from src.db.database import get_db
from src.db.models import ACLTemplate, User
from src.kb_service import KBError, get_accessible_kb
from src.middleware.identity import get_current_user
from src.team_auth import effective_role, require_editor


router = APIRouter()


class ACLTemplateBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    kb_id: str = Field(..., min_length=1, max_length=36)
    acl: str = Field(..., min_length=1, max_length=512)
    department: str = Field("", max_length=100)
    description: str = Field("", max_length=500)


def _row_dict(row: ACLTemplate) -> Dict[str, Any]:
    return {
        "id": row.id,
        "kb_id": row.kb_id,
        "name": row.name,
        "acl": row.acl,
        "department": row.department or "",
        "description": row.description or "",
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def resolve_acl_template(
    db: Session,
    user: User,
    kb_id: str,
    template_id: Optional[str],
) -> Optional[Dict[str, Any]]:
    if not template_id:
        return None
    try:
        get_accessible_kb(db, user, kb_id, "editor")
    except KBError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    row = (
        db.query(ACLTemplate)
        .filter(ACLTemplate.id == template_id, ACLTemplate.kb_id == kb_id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="ACL 模板不存在")
    return _row_dict(row)


@router.get("/api/v1/acl/templates", tags=["权限"])
def list_acl_templates(
    kb_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    try:
        get_accessible_kb(db, current_user, kb_id, "viewer")
    except KBError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    rows = (
        db.query(ACLTemplate)
        .filter(ACLTemplate.kb_id == kb_id)
        .order_by(ACLTemplate.name.asc())
        .all()
    )
    return {"kb_id": kb_id, "templates": [_row_dict(row) for row in rows], "total": len(rows)}


@router.post("/api/v1/acl/templates", status_code=201, tags=["权限"])
def create_acl_template(
    body: ACLTemplateBody,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    try:
        get_accessible_kb(db, current_user, body.kb_id, "editor")
        acl = normalize_acl(body.acl)
    except KBError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    row = ACLTemplate(
        user_id=current_user.id,
        kb_id=body.kb_id,
        name=body.name.strip(),
        acl=acl,
        department=body.department.strip() or None,
        description=body.description.strip(),
    )
    db.add(row)
    try:
        db.commit()
        db.refresh(row)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="同名 ACL 模板已存在") from exc
    return _row_dict(row)


@router.delete("/api/v1/acl/templates/{template_id}", tags=["权限"])
def delete_acl_template(
    template_id: str,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    row = db.query(ACLTemplate).filter(ACLTemplate.id == template_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="ACL 模板不存在")
    try:
        kb = get_accessible_kb(db, current_user, row.kb_id, "editor")
    except KBError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if row.user_id != current_user.id and effective_role(current_user) != "admin" and kb.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="只有模板创建者或知识库所有者可以删除")
    db.delete(row)
    db.commit()
    return {"deleted": template_id}


__all__ = ["resolve_acl_template", "router"]
