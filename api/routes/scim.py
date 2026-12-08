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
    DirectoryGroup,
    DirectoryGroupKnowledgeBase,
    DirectoryGroupMember,
    KnowledgeBase,
    User,
)
from src.sso_service import apply_directory_groups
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
GROUP_SCHEMA = "urn:ietf:params:scim:schemas:core:2.0:Group"
ZHIGE_GROUP_SCHEMA = "urn:ietf:params:scim:schemas:extension:zhige:2.0:Group"
_FILTER_RE = re.compile(r'^userName\s+eq\s+"([^"]{1,255})"$', re.IGNORECASE)
_GROUP_FILTER_RE = re.compile(r'^displayName\s+eq\s+"([^"]{1,255})"$', re.IGNORECASE)


def _scim_bool(value: Any, field: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in {"true", "false"}:
        return value.strip().lower() == "true"
    raise HTTPException(status_code=400, detail=f"SCIM {field} 必须为布尔值")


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


class SCIMPatchOperation(BaseModel):
    op: str
    path: Optional[str] = None
    value: Any = None


class SCIMPatchBody(BaseModel):
    schemas: List[str] = Field(default_factory=list)
    Operations: List[SCIMPatchOperation] = Field(default_factory=list)


class SCIMGroupMember(BaseModel):
    value: str = Field(..., min_length=1, max_length=36)
    display: str = Field("", max_length=255)


class SCIMGroupBody(BaseModel):
    schemas: List[str] = Field(default_factory=lambda: [GROUP_SCHEMA])
    externalId: Optional[str] = Field(None, max_length=255)
    displayName: str = Field(..., min_length=1, max_length=255)
    members: List[SCIMGroupMember] = Field(default_factory=list, max_length=5000)
    role: Optional[str] = Field(None, pattern="^(viewer|editor|admin)$")
    department: str = Field("", max_length=100)
    knowledgeBaseIds: List[str] = Field(default_factory=list, max_length=500)
    active: bool = True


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
        base_role=role,
        base_department=body.department.strip(),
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
    user.base_role = role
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
    user.base_role = role
    user.role = role
    user.is_admin = role == "admin"
    user.department = department
    user.base_department = department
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


def _group_knowledge_bases(db: Session, group_id: str) -> List[KnowledgeBase]:
    return (
        db.query(KnowledgeBase)
        .join(
            DirectoryGroupKnowledgeBase,
            DirectoryGroupKnowledgeBase.kb_id == KnowledgeBase.id,
        )
        .filter(DirectoryGroupKnowledgeBase.group_id == group_id)
        .all()
    )


def _group_resource(db: Session, group: DirectoryGroup) -> Dict[str, Any]:
    members = (
        db.query(User)
        .join(DirectoryGroupMember, DirectoryGroupMember.user_id == User.id)
        .filter(DirectoryGroupMember.group_id == group.id)
        .order_by(User.username.asc())
        .all()
    )
    kbs = _group_knowledge_bases(db, group.id)
    return {
        "schemas": [GROUP_SCHEMA, ZHIGE_GROUP_SCHEMA],
        "id": group.id,
        "externalId": group.external_id,
        "displayName": group.display_name,
        "members": [
            {"value": user.id, "display": user.username, "$ref": f"../Users/{user.id}"}
            for user in members
        ],
        "role": group.mapped_role,
        "department": group.mapped_department or "",
        "knowledgeBaseIds": [kb.id for kb in kbs],
        "active": bool(group.active),
        "meta": {
            "resourceType": "Group",
            "created": group.created_at.isoformat() if group.created_at else None,
            "lastModified": group.updated_at.isoformat() if group.updated_at else None,
        },
    }


def _group_members(db: Session, body: SCIMGroupBody) -> List[User]:
    ids = [item.value.strip() for item in body.members]
    if len(ids) != len(set(ids)):
        raise HTTPException(status_code=400, detail="SCIM Group 成员不能重复")
    if not ids:
        return []
    users = db.query(User).filter(User.id.in_(ids), User.is_active.is_(True)).all()
    found = {user.id for user in users}
    missing = sorted(set(ids) - found)
    if missing:
        raise HTTPException(status_code=400, detail=f"SCIM Group 成员不存在或已停用: {missing[0]}")
    return users


def _group_kbs(db: Session, ids: List[str]) -> List[KnowledgeBase]:
    unique = list(dict.fromkeys(str(value).strip() for value in ids if str(value).strip()))
    if not unique:
        return []
    rows = db.query(KnowledgeBase).filter(KnowledgeBase.id.in_(unique)).all()
    found = {row.id for row in rows}
    missing = sorted(set(unique) - found)
    if missing:
        raise HTTPException(status_code=400, detail=f"知识库不存在: {missing[0]}")
    return rows


def _sync_group_relations(
    db: Session,
    group: DirectoryGroup,
    users: List[User],
    knowledge_bases: List[KnowledgeBase],
    *,
    commit: bool = True,
) -> None:
    affected = {
        row[0]
        for row in db.query(DirectoryGroupMember.user_id)
        .filter(DirectoryGroupMember.group_id == group.id)
        .all()
    }
    affected.update(user.id for user in users)
    db.query(DirectoryGroupMember).filter(DirectoryGroupMember.group_id == group.id).delete(
        synchronize_session=False
    )
    db.query(DirectoryGroupKnowledgeBase).filter(
        DirectoryGroupKnowledgeBase.group_id == group.id
    ).delete(synchronize_session=False)
    for user in users:
        db.add(DirectoryGroupMember(group_id=group.id, user_id=user.id))
    for kb in knowledge_bases:
        db.add(
            DirectoryGroupKnowledgeBase(
                group_id=group.id,
                kb_id=kb.id,
                role="editor" if group.mapped_role in {"editor", "admin"} else "viewer",
            )
        )
    db.flush()
    _apply_effective_groups(db, affected)
    if commit:
        db.commit()


def _apply_effective_groups(db: Session, user_ids: set[str]) -> None:
    """Recompute directory-derived role/department inside the caller transaction."""
    from src.db.models import DirectoryGroup as _Group

    for user_id in sorted(user_ids):
        names = [
            row[0]
            for row in db.query(_Group.display_name)
            .join(DirectoryGroupMember, DirectoryGroupMember.group_id == _Group.id)
            .filter(DirectoryGroupMember.user_id == user_id, _Group.active.is_(True))
            .all()
        ]
        user = db.query(User).filter(User.id == user_id).first()
        if user is not None:
            apply_directory_groups(db, user, names, commit=False)


@router.get("/scim/v2/Groups", dependencies=[Depends(require_scim_token)])
def list_scim_groups(
    filter: str = Query("", max_length=300),
    startIndex: int = Query(1, ge=1),
    count: int = Query(100, ge=1, le=200),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    query = db.query(DirectoryGroup).order_by(DirectoryGroup.display_name.asc())
    if filter:
        match = _GROUP_FILTER_RE.fullmatch(filter.strip())
        if not match:
            raise HTTPException(status_code=400, detail='仅支持 displayName eq "value" 过滤')
        query = query.filter(DirectoryGroup.display_name == match.group(1))
    total = query.count()
    rows = query.offset(startIndex - 1).limit(count).all()
    return {
        "schemas": ["urn:ietf:params:scim:api:messages:2.0:ListResponse"],
        "totalResults": total,
        "startIndex": startIndex,
        "itemsPerPage": len(rows),
        "Resources": [_group_resource(db, row) for row in rows],
    }


@router.post("/scim/v2/Groups", status_code=201, dependencies=[Depends(require_scim_token)])
def create_scim_group(body: SCIMGroupBody, db: Session = Depends(get_db)) -> Dict[str, Any]:
    display = body.displayName.strip()
    if db.query(DirectoryGroup).filter(
        (DirectoryGroup.display_name == display)
        | (DirectoryGroup.external_id == body.externalId if body.externalId else False)
    ).first():
        raise HTTPException(status_code=409, detail="SCIM Group 已存在")
    users = _group_members(db, body)
    kbs = _group_kbs(db, body.knowledgeBaseIds)
    group = DirectoryGroup(
        external_id=body.externalId,
        display_name=display,
        source="scim",
        mapped_role=body.role,
        mapped_department=body.department.strip(),
        active=body.active,
    )
    db.add(group)
    db.flush()
    _sync_group_relations(db, group, users, kbs, commit=False)
    db.commit()
    db.refresh(group)
    _audit(db, f"scim:group:{group.id}", {"operation": "create", "display_name": display})
    return _group_resource(db, group)


@router.get("/scim/v2/Groups/{group_id}", dependencies=[Depends(require_scim_token)])
def get_scim_group(group_id: str, db: Session = Depends(get_db)) -> Dict[str, Any]:
    group = db.query(DirectoryGroup).filter(DirectoryGroup.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="SCIM Group 不存在")
    return _group_resource(db, group)


@router.put("/scim/v2/Groups/{group_id}", dependencies=[Depends(require_scim_token)])
def replace_scim_group(
    group_id: str,
    body: SCIMGroupBody,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    group = db.query(DirectoryGroup).filter(DirectoryGroup.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="SCIM Group 不存在")
    display = body.displayName.strip()
    conflict = db.query(DirectoryGroup).filter(
        DirectoryGroup.id != group.id,
        (DirectoryGroup.display_name == display)
        | (DirectoryGroup.external_id == body.externalId if body.externalId else False),
    ).first()
    if conflict is not None:
        raise HTTPException(status_code=409, detail="SCIM Group 名称或 externalId 已被使用")
    users = _group_members(db, body)
    kbs = _group_kbs(db, body.knowledgeBaseIds)
    group.external_id = body.externalId
    group.display_name = display
    group.mapped_role = body.role
    group.mapped_department = body.department.strip()
    group.active = body.active
    _sync_group_relations(db, group, users, kbs, commit=False)
    db.commit()
    _audit(db, f"scim:group:{group.id}", {"operation": "replace", "display_name": display})
    return _group_resource(db, group)


@router.patch("/scim/v2/Groups/{group_id}", dependencies=[Depends(require_scim_token)])
def patch_scim_group(
    group_id: str,
    body: SCIMPatchBody,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    group = db.query(DirectoryGroup).filter(DirectoryGroup.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="SCIM Group 不存在")
    member_ids = {
        row[0]
        for row in db.query(DirectoryGroupMember.user_id)
        .filter(DirectoryGroupMember.group_id == group.id)
        .all()
    }
    kb_ids = {
        row[0]
        for row in db.query(DirectoryGroupKnowledgeBase.kb_id)
        .filter(DirectoryGroupKnowledgeBase.group_id == group.id)
        .all()
    }
    display = group.display_name
    external_id = group.external_id
    role = group.mapped_role
    department = group.mapped_department or ""
    active = bool(group.active)
    for operation in body.Operations:
        action = operation.op.strip().lower()
        if action not in {"add", "replace", "remove"}:
            raise HTTPException(status_code=400, detail="SCIM Group PATCH 仅支持 add/replace/remove")
        path = (operation.path or "").strip()
        values = operation.value if isinstance(operation.value, dict) else None
        if values is not None:
            if action == "remove":
                incoming_members = values.get("members")
                if incoming_members is not None:
                    if not isinstance(incoming_members, list):
                        raise HTTPException(status_code=400, detail="members PATCH value 必须为列表")
                    ids = {str(item.get("value") if isinstance(item, dict) else item) for item in incoming_members}
                    member_ids -= ids
                incoming_kbs = values.get("knowledgeBaseIds")
                if incoming_kbs is not None:
                    if not isinstance(incoming_kbs, list):
                        raise HTTPException(status_code=400, detail="knowledgeBaseIds PATCH value 必须为列表")
                    kb_ids -= {str(item) for item in incoming_kbs}
                if "externalId" in values:
                    external_id = None
                if "role" in values:
                    role = None
                if "department" in values:
                    department = ""
                if "active" in values:
                    raise HTTPException(status_code=400, detail="不能移除 SCIM Group active 属性")
                continue
            if "displayName" in values:
                display = str(values.get("displayName") or "")
            if "externalId" in values:
                external_id = values.get("externalId")
            if "role" in values:
                role = values.get("role")
            if "department" in values:
                department = str(values.get("department") or "")[:100]
            if "active" in values:
                active = _scim_bool(values.get("active"), "active")
            incoming_members = values.get("members")
            if incoming_members is not None:
                if not isinstance(incoming_members, list):
                    raise HTTPException(status_code=400, detail="members PATCH value 必须为列表")
                ids = {str(item.get("value") if isinstance(item, dict) else item) for item in incoming_members}
                member_ids = ids if action == "replace" else member_ids | ids
            incoming_kbs = values.get("knowledgeBaseIds")
            if incoming_kbs is not None:
                if not isinstance(incoming_kbs, list):
                    raise HTTPException(status_code=400, detail="knowledgeBaseIds PATCH value 必须为列表")
                ids = {str(item) for item in incoming_kbs}
                kb_ids = ids if action == "replace" else kb_ids | ids
            continue
        key = path.split("[", 1)[0].lower()
        if key == "members":
            if action == "remove":
                match = re.search(r'value\s+eq\s+"([^"]+)"', path, re.IGNORECASE)
                if match:
                    member_ids.discard(match.group(1))
                elif operation.value is not None:
                    member_ids.discard(str(operation.value))
            elif isinstance(operation.value, list):
                ids = {str(item.get("value") if isinstance(item, dict) else item) for item in operation.value}
                member_ids = ids if action == "replace" else member_ids | ids
            else:
                raise HTTPException(status_code=400, detail="members PATCH value 必须为列表")
        elif key == "knowledgebaseids":
            if action == "remove" and isinstance(operation.value, str):
                kb_ids.discard(operation.value)
            elif isinstance(operation.value, list):
                kb_ids = set(map(str, operation.value)) if action == "replace" else kb_ids | set(map(str, operation.value))
            else:
                raise HTTPException(status_code=400, detail="knowledgeBaseIds PATCH value 必须为列表")
        elif key == "displayname" and action != "remove":
            display = str(operation.value or "")
        elif key == "externalid":
            external_id = None if action == "remove" else str(operation.value or "")
        elif key == "role":
            role = None if action == "remove" else normalize_role(str(operation.value or ""))
        elif key == "department":
            department = "" if action == "remove" else str(operation.value or "")[:100]
        elif key == "active" and action != "remove":
            active = _scim_bool(operation.value, "active")
        else:
            raise HTTPException(status_code=400, detail=f"不支持的 SCIM Group PATCH 路径: {path}")
    if not display.strip():
        raise HTTPException(status_code=400, detail="Group displayName 不能为空")
    conflict = db.query(DirectoryGroup).filter(
        DirectoryGroup.id != group.id, DirectoryGroup.display_name == display.strip()
    ).first()
    if conflict is not None:
        raise HTTPException(status_code=409, detail="SCIM Group 名称已被使用")
    users = db.query(User).filter(User.id.in_(member_ids), User.is_active.is_(True)).all() if member_ids else []
    if {user.id for user in users} != member_ids:
        raise HTTPException(status_code=400, detail="SCIM Group 包含不存在或已停用成员")
    kbs = db.query(KnowledgeBase).filter(KnowledgeBase.id.in_(kb_ids)).all() if kb_ids else []
    if {kb.id for kb in kbs} != kb_ids:
        raise HTTPException(status_code=400, detail="SCIM Group 包含不存在的知识库")
    group.display_name = display.strip()
    group.external_id = external_id
    group.mapped_role = role
    group.mapped_department = department
    group.active = active
    _sync_group_relations(db, group, users, kbs, commit=False)
    db.commit()
    _audit(db, f"scim:group:{group.id}", {"operation": "patch", "display_name": group.display_name})
    return _group_resource(db, group)


@router.delete("/scim/v2/Groups/{group_id}", status_code=204, dependencies=[Depends(require_scim_token)])
def delete_scim_group(group_id: str, db: Session = Depends(get_db)) -> Response:
    group = db.query(DirectoryGroup).filter(DirectoryGroup.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="SCIM Group 不存在")
    affected = [
        row[0]
        for row in db.query(DirectoryGroupMember.user_id)
        .filter(DirectoryGroupMember.group_id == group.id)
        .all()
    ]
    db.query(DirectoryGroupMember).filter(DirectoryGroupMember.group_id == group.id).delete()
    db.query(DirectoryGroupKnowledgeBase).filter(
        DirectoryGroupKnowledgeBase.group_id == group.id
    ).delete()
    db.delete(group)
    db.flush()
    _apply_effective_groups(db, set(affected))
    db.commit()
    _audit(db, f"scim:group:{group_id}", {"operation": "delete"})
    return Response(status_code=204)


__all__ = ["require_scim_token", "router"]
