"""Minimal SCIM 2.0 user provisioning for enterprise directories.

This endpoint supports account lifecycle synchronization. It does not replace
an SSO provider, and group-to-knowledge-base mapping remains explicit.
"""
from __future__ import annotations

import hmac
import os
import re
import secrets
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from src.db.database import get_db
from src.db.models import (
    GroupKnowledgeAccess,
    KnowledgeBase,
    KnowledgeBaseMember,
    OrganizationGroup,
    User,
)
from src.middleware.audit import AuditAction, get_audit_logger
from src.team_auth import (
    effective_role,
    hash_password,
    normalize_role,
    revoke_user_sessions,
    team_mode,
)


router = APIRouter()
SCIM_SCHEMA = "urn:ietf:params:scim:schemas:core:2.0:User"
ZHIGE_SCHEMA = "urn:ietf:params:scim:schemas:extension:zhige:2.0:User"
_FILTER_RE = re.compile(r'^userName\s+eq\s+"([^"]{1,255})"$', re.IGNORECASE)


class SCIMEmail(BaseModel):
    value: str
    primary: bool = True


class SCIMName(BaseModel):
    formatted: str = ""


class SCIMUserBody(BaseModel):
    schemas: List[str] = Field(default_factory=lambda: [SCIM_SCHEMA])
    externalId: Optional[str] = Field(None, max_length=255)
    userName: str = Field(..., min_length=2, max_length=50)
    name: SCIMName = Field(default_factory=SCIMName)
    emails: List[SCIMEmail] = Field(default_factory=list)
    active: bool = True
    department: str = Field("", max_length=100)
    role: str = Field("viewer", pattern="^(viewer|editor|admin)$")


class SCIMMember(BaseModel):
    value: str
    display: Optional[str] = None


class SCIMKnowledgeRole(BaseModel):
    kbId: str = Field(..., min_length=1, max_length=36)
    access: str = Field("viewer", pattern="^(viewer|editor)$")


class SCIMGroupBody(BaseModel):
    schemas: List[str] = Field(default_factory=lambda: ["urn:ietf:params:scim:schemas:core:2.0:Group"])
    externalId: Optional[str] = Field(None, max_length=160)
    displayName: str = Field(..., min_length=1, max_length=160)
    members: List[SCIMMember] = Field(default_factory=list, max_length=5000)
    active: bool = True
    knowledgeBaseRoles: List[SCIMKnowledgeRole] = Field(default_factory=list, max_length=100)


class SCIMPatchOperation(BaseModel):
    op: str
    path: Optional[str] = None
    value: Any = None


class SCIMPatchBody(BaseModel):
    schemas: List[str] = Field(default_factory=list)
    Operations: List[SCIMPatchOperation] = Field(default_factory=list)


def _setting() -> str:
    return os.getenv("ZHIGE_SCIM_TOKEN", "").strip()


def require_scim_token(
    authorization: str = Header("", alias="Authorization"),
) -> None:
    if not team_mode():
        raise HTTPException(status_code=409, detail="SCIM 仅在 ZHIGE_AUTH_MODE=team 下可用")
    configured = _setting()
    if len(configured) < 16:
        raise HTTPException(status_code=503, detail="未配置至少 16 字符的 ZHIGE_SCIM_TOKEN")
    expected = "Bearer " + configured
    if not hmac.compare_digest(authorization.strip(), expected):
        raise HTTPException(status_code=401, detail="SCIM 令牌无效")


def _user_resource(user: User) -> Dict[str, Any]:
    primary_email = user.email or f"{user.username}@directory.local"
    return {
        "schemas": [SCIM_SCHEMA, ZHIGE_SCHEMA],
        "id": user.id,
        "userName": user.username,
        "name": {"formatted": user.username},
        "emails": [{"value": primary_email, "primary": True}],
        "active": bool(user.is_active),
        "department": user.department or "",
        "role": effective_role(user),
        "meta": {
            "resourceType": "User",
            "created": user.created_at.isoformat() if user.created_at else None,
            "lastModified": user.updated_at.isoformat() if user.updated_at else None,
        },
    }


def _group_members(db: Session, group: OrganizationGroup) -> List[User]:
    try:
        values = __import__("json").loads(group.members_json or "[]")
    except Exception:
        values = []
    ids = [str(item) for item in values if str(item).strip()]
    if not ids:
        return []
    return db.query(User).filter(User.id.in_(ids)).all()


def _group_resource(db: Session, group: OrganizationGroup) -> Dict[str, Any]:
    members = _group_members(db, group)
    mappings = (
        db.query(GroupKnowledgeAccess)
        .filter(GroupKnowledgeAccess.group_id == group.id)
        .all()
    )
    return {
        "schemas": [
            "urn:ietf:params:scim:schemas:core:2.0:Group",
            "urn:ietf:params:scim:schemas:extension:zhige:2.0:Group",
        ],
        "id": group.id,
        "externalId": group.external_id,
        "displayName": group.display_name,
        "active": bool(group.active),
        "members": [
            {"value": item.id, "display": item.username}
            for item in members
        ],
        "knowledgeBaseRoles": [
            {"kbId": item.kb_id, "access": item.access}
            for item in mappings
        ],
        "meta": {
            "resourceType": "Group",
            "created": group.created_at.isoformat() if group.created_at else None,
            "lastModified": group.updated_at.isoformat() if group.updated_at else None,
        },
    }


def _sync_group(
    db: Session,
    *,
    group: OrganizationGroup,
    members: List[SCIMMember],
    mappings: List[SCIMKnowledgeRole],
) -> None:
    users: List[User] = []
    for member in members:
        value = member.value.strip()
        user = (
            db.query(User)
            .filter((User.id == value) | (User.username == value), User.is_active.is_(True))
            .first()
        )
        if user is not None and user not in users:
            users.append(user)
    group.members_json = __import__("json").dumps([user.id for user in users])
    db.query(GroupKnowledgeAccess).filter(
        GroupKnowledgeAccess.group_id == group.id
    ).delete(synchronize_session=False)
    for item in mappings:
        kb = db.query(KnowledgeBase).filter(KnowledgeBase.id == item.kbId).first()
        if kb is None:
            continue
        db.add(
            GroupKnowledgeAccess(
                group_id=group.id,
                kb_id=item.kbId,
                access=item.access,
            )
        )
    # Group-managed memberships are tagged so a later group removal cannot
    # delete a direct membership created by a knowledge-base owner.
    db.query(KnowledgeBaseMember).filter(
        KnowledgeBaseMember.source_group_id == group.id
    ).delete(synchronize_session=False)
    if group.active:
        for item in mappings:
            for user in users:
                existing = (
                    db.query(KnowledgeBaseMember)
                    .filter(
                        KnowledgeBaseMember.kb_id == item.kbId,
                        KnowledgeBaseMember.user_id == user.id,
                    )
                    .first()
                )
                if existing is not None:
                    if existing.source_group_id == group.id:
                        existing.role = item.access
                    continue
                db.add(
                    KnowledgeBaseMember(
                        kb_id=item.kbId,
                        user_id=user.id,
                        role=item.access,
                        source_group_id=group.id,
                    )
                )


def _email(body: SCIMUserBody) -> str:
    primary = next((item.value for item in body.emails if item.primary), None)
    value = str(primary or (body.emails[0].value if body.emails else "")).strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
        value = f"{body.userName.strip().lower()}@directory.local"
    return value


def _audit(db: Session, resource: str, details: Dict[str, Any]) -> None:
    try:
        get_audit_logger().log(
            AuditAction.CONFIG_CHANGE,
            user_id="scim",
            resource=resource,
            details={"source": "scim_v2", **details},
            db=db,
        )
    except Exception:
        pass


def _last_active_admin(db: Session, user: User, *, deactivate: bool, role: str) -> bool:
    removing = deactivate or (effective_role(user) == "admin" and role != "admin")
    if not removing or effective_role(user) != "admin" or not user.is_active:
        return False
    return (
        db.query(User)
        .filter(
            User.id != user.id,
            User.is_active.is_(True),
            (User.role == "admin") | (User.is_admin.is_(True)),
        )
        .count()
        == 0
    )


@router.get("/scim/v2/ServiceProviderConfig", dependencies=[Depends(require_scim_token)])
def service_provider_config() -> Dict[str, Any]:
    return {
        "schemas": ["urn:ietf:params:scim:schemas:core:2.0:ServiceProviderConfig"],
        "patch": {"supported": True},
        "bulk": {"supported": False, "maxOperations": 0, "maxPayloadSize": 0},
        "filter": {"supported": True, "maxResults": 200},
        "changePassword": {"supported": False},
        "sort": {"supported": False},
        "etag": {"supported": False},
        "authenticationSchemes": [
            {"type": "oauthbearertoken", "name": "Bearer token", "primary": True}
        ],
    }


@router.get("/scim/v2/Users", dependencies=[Depends(require_scim_token)])
def list_scim_users(
    filter: str = Query("", max_length=300),
    startIndex: int = Query(1, ge=1),
    count: int = Query(100, ge=1, le=200),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    query = db.query(User).order_by(User.created_at.asc())
    if filter:
        match = _FILTER_RE.fullmatch(filter.strip())
        if not match:
            raise HTTPException(status_code=400, detail="仅支持 userName eq \"value\" 过滤")
        value = match.group(1)
        query = query.filter(User.username == value)
    total = query.count()
    rows = query.offset(startIndex - 1).limit(count).all()
    return {
        "schemas": ["urn:ietf:params:scim:api:messages:2.0:ListResponse"],
        "totalResults": total,
        "startIndex": startIndex,
        "itemsPerPage": len(rows),
        "Resources": [_user_resource(row) for row in rows],
    }


@router.post("/scim/v2/Users", status_code=201, dependencies=[Depends(require_scim_token)])
def create_scim_user(body: SCIMUserBody, db: Session = Depends(get_db)) -> Dict[str, Any]:
    username = body.userName.strip()
    email = _email(body)
    existing = db.query(User).filter((User.username == username) | (User.email == email)).first()
    if existing is not None:
        raise HTTPException(status_code=409, detail="SCIM 用户已存在")
    role = normalize_role(body.role)
    user = User(
        username=username,
        email=email,
        department=body.department.strip(),
        role=role,
        is_admin=role == "admin",
        is_active=body.active,
        password_hash=hash_password(secrets.token_urlsafe(32)),
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    _audit(db, f"scim:user:{user.id}", {"operation": "create", "username": user.username})
    return _user_resource(user)


@router.get("/scim/v2/Users/{user_id}", dependencies=[Depends(require_scim_token)])
def get_scim_user(user_id: str, db: Session = Depends(get_db)) -> Dict[str, Any]:
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise HTTPException(status_code=404, detail="SCIM 用户不存在")
    return _user_resource(user)


@router.put("/scim/v2/Users/{user_id}", dependencies=[Depends(require_scim_token)])
def replace_scim_user(
    user_id: str,
    body: SCIMUserBody,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise HTTPException(status_code=404, detail="SCIM 用户不存在")
    role = normalize_role(body.role)
    if _last_active_admin(db, user, deactivate=not body.active, role=role):
        raise HTTPException(status_code=409, detail="必须至少保留一个启用中的管理员")
    username = body.userName.strip()
    email = _email(body)
    conflict = (
        db.query(User)
        .filter(User.id != user.id, (User.username == username) | (User.email == email))
        .first()
    )
    if conflict is not None:
        raise HTTPException(status_code=409, detail="SCIM 用户名或邮箱已被其他账号使用")
    user.username = username
    user.email = email
    user.department = body.department.strip()
    user.role = role
    user.is_admin = role == "admin"
    user.is_active = body.active
    if not body.active:
        revoke_user_sessions(db, user.id)
    db.commit()
    db.refresh(user)
    _audit(db, f"scim:user:{user.id}", {"operation": "replace", "active": body.active})
    return _user_resource(user)


@router.patch("/scim/v2/Users/{user_id}", dependencies=[Depends(require_scim_token)])
def patch_scim_user(
    user_id: str,
    body: SCIMPatchBody,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise HTTPException(status_code=404, detail="SCIM 用户不存在")
    role = effective_role(user)
    active = bool(user.is_active)
    department = user.department or ""
    for operation in body.Operations:
        path = (operation.path or "").lower()
        if operation.op.lower() not in {"replace", "add"}:
            raise HTTPException(status_code=400, detail="SCIM PATCH 仅支持 add/replace")
        values = operation.value if isinstance(operation.value, dict) else {path: operation.value}
        if not path and isinstance(values, dict):
            path = ""
        if (path or "active") in {"active", "urn:ietf:params:scim:schemas:core:2.0:user:active"} and "active" in values:
            active = bool(values["active"])
        elif (path or "role") in {"role", "urn:ietf:params:scim:schemas:extension:zhige:2.0:user:role"} and "role" in values:
            role = normalize_role(values["role"])
        elif (path or "department") in {"department", "urn:ietf:params:scim:schemas:extension:zhige:2.0:user:department"} and "department" in values:
            department = str(values["department"] or "")[:100]
    if _last_active_admin(db, user, deactivate=not active, role=role):
        raise HTTPException(status_code=409, detail="必须至少保留一个启用中的管理员")
    user.is_active = active
    user.role = role
    user.is_admin = role == "admin"
    user.department = department
    if not active:
        revoke_user_sessions(db, user.id)
    db.commit()
    db.refresh(user)
    _audit(db, f"scim:user:{user.id}", {"operation": "patch", "active": active})
    return _user_resource(user)


@router.delete("/scim/v2/Users/{user_id}", status_code=204, dependencies=[Depends(require_scim_token)])
def deactivate_scim_user(user_id: str, db: Session = Depends(get_db)) -> Response:
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise HTTPException(status_code=404, detail="SCIM 用户不存在")
    if _last_active_admin(db, user, deactivate=True, role=user.role):
        raise HTTPException(status_code=409, detail="必须至少保留一个启用中的管理员")
    user.is_active = False
    revoke_user_sessions(db, user.id)
    db.commit()
    _audit(db, f"scim:user:{user.id}", {"operation": "deactivate"})
    return Response(status_code=204)


@router.get("/scim/v2/Groups", dependencies=[Depends(require_scim_token)])
def list_scim_groups(
    startIndex: int = Query(1, ge=1),
    count: int = Query(100, ge=1, le=200),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    query = db.query(OrganizationGroup).order_by(OrganizationGroup.created_at.asc())
    total = query.count()
    rows = query.offset(startIndex - 1).limit(count).all()
    return {
        "schemas": ["urn:ietf:params:scim:api:messages:2.0:ListResponse"],
        "totalResults": total,
        "startIndex": startIndex,
        "itemsPerPage": len(rows),
        "Resources": [_group_resource(db, row) for row in rows],
    }


@router.post(
    "/scim/v2/Groups",
    status_code=201,
    dependencies=[Depends(require_scim_token)],
)
def create_scim_group(body: SCIMGroupBody, db: Session = Depends(get_db)) -> Dict[str, Any]:
    if body.externalId and (
        db.query(OrganizationGroup)
        .filter(OrganizationGroup.external_id == body.externalId)
        .first()
    ):
        raise HTTPException(status_code=409, detail="SCIM 组已存在")
    group = OrganizationGroup(
        external_id=body.externalId,
        display_name=body.displayName.strip(),
        active=body.active,
    )
    db.add(group)
    db.flush()
    _sync_group(db, group=group, members=body.members, mappings=body.knowledgeBaseRoles)
    db.commit()
    db.refresh(group)
    _audit(db, f"scim:group:{group.id}", {"operation": "create"})
    return _group_resource(db, group)


@router.get(
    "/scim/v2/Groups/{group_id}",
    dependencies=[Depends(require_scim_token)],
)
def get_scim_group(group_id: str, db: Session = Depends(get_db)) -> Dict[str, Any]:
    group = db.query(OrganizationGroup).filter(OrganizationGroup.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="SCIM 组不存在")
    return _group_resource(db, group)


@router.put(
    "/scim/v2/Groups/{group_id}",
    dependencies=[Depends(require_scim_token)],
)
def replace_scim_group(
    group_id: str,
    body: SCIMGroupBody,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    group = db.query(OrganizationGroup).filter(OrganizationGroup.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="SCIM 组不存在")
    group.external_id = body.externalId
    group.display_name = body.displayName.strip()
    group.active = body.active
    _sync_group(db, group=group, members=body.members, mappings=body.knowledgeBaseRoles)
    db.commit()
    db.refresh(group)
    _audit(db, f"scim:group:{group.id}", {"operation": "replace"})
    return _group_resource(db, group)


@router.patch(
    "/scim/v2/Groups/{group_id}",
    dependencies=[Depends(require_scim_token)],
)
def patch_scim_group(
    group_id: str,
    body: SCIMPatchBody,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    group = db.query(OrganizationGroup).filter(OrganizationGroup.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="SCIM 组不存在")
    current = _group_resource(db, group)
    members = [SCIMMember(**item) for item in current["members"]]
    mappings = [SCIMKnowledgeRole(**item) for item in current["knowledgeBaseRoles"]]
    active = bool(group.active)
    for operation in body.Operations:
        path = (operation.path or "").lower()
        if operation.op.lower() not in {"add", "replace", "remove"}:
            raise HTTPException(status_code=400, detail="SCIM Group PATCH 仅支持 add/replace/remove")
        if path in {"members", "urn:ietf:params:scim:schemas:core:2.0:group:members"}:
            if operation.op.lower() == "remove":
                member_values = {
                    str((item or {}).get("value") or "")
                    for item in (operation.value or [])
                    if isinstance(item, dict)
                }
                members = [item for item in members if item.value not in member_values]
            else:
                values = operation.value if isinstance(operation.value, list) else [operation.value]
                for item in values:
                    if isinstance(item, dict) and item.get("value"):
                        candidate = SCIMMember(**item)
                        members = [old for old in members if old.value != candidate.value] + [candidate]
        elif path in {
            "knowledgebaseroles",
            "urn:ietf:params:scim:schemas:extension:zhige:2.0:group:knowledgebaseroles",
        }:
            values = operation.value if isinstance(operation.value, list) else [operation.value]
            if operation.op.lower() == "remove":
                remove_ids = {str((item or {}).get("kbId") or "") for item in values if isinstance(item, dict)}
                mappings = [item for item in mappings if item.kbId not in remove_ids]
            else:
                for item in values:
                    if isinstance(item, dict) and item.get("kbId"):
                        candidate = SCIMKnowledgeRole(**item)
                        mappings = [old for old in mappings if old.kbId != candidate.kbId] + [candidate]
        elif path == "active" or (not path and isinstance(operation.value, dict) and "active" in operation.value):
            value = operation.value.get("active") if isinstance(operation.value, dict) else operation.value
            active = bool(value)
        elif path == "displayname":
            group.display_name = str(operation.value or group.display_name)[:160]
    group.active = active
    _sync_group(db, group=group, members=members, mappings=mappings)
    db.commit()
    db.refresh(group)
    _audit(db, f"scim:group:{group.id}", {"operation": "patch"})
    return _group_resource(db, group)


@router.delete(
    "/scim/v2/Groups/{group_id}",
    status_code=204,
    dependencies=[Depends(require_scim_token)],
)
def delete_scim_group(group_id: str, db: Session = Depends(get_db)) -> Response:
    group = db.query(OrganizationGroup).filter(OrganizationGroup.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="SCIM 组不存在")
    group.active = False
    _sync_group(db, group=group, members=[], mappings=[])
    db.commit()
    _audit(db, f"scim:group:{group.id}", {"operation": "deactivate"})
    return Response(status_code=204)


__all__ = ["require_scim_token", "router"]
