from __future__ import annotations

import json

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.requests import Request

from api.routes import oidc
from api.routes.scim import (
    SCIMGroupBody,
    SCIMKnowledgeRole,
    SCIMMember,
    SCIMPatchBody,
    SCIMPatchOperation,
    create_scim_group,
    patch_scim_group,
)
from src.db.models import (
    AuthSession,
    Base,
    GroupKnowledgeAccess,
    KnowledgeBase,
    KnowledgeBaseMember,
    OrganizationGroup,
    User,
)
from src.team_auth import SESSION_COOKIE


def _db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)()


def test_scim_group_members_and_kb_mapping_sync(monkeypatch):
    monkeypatch.setenv("ZHIGE_AUTH_MODE", "team")
    db = _db()
    try:
        owner = User(
            username="owner",
            email="owner@example.com",
            department="legal",
            role="admin",
            is_admin=True,
            is_active=True,
        )
        member = User(
            username="alice",
            email="alice@example.com",
            department="legal",
            role="viewer",
            is_active=True,
        )
        kb = KnowledgeBase(
            user_id="owner",
            name="法务库",
            collection_name="legal",
            is_default=False,
        )
        db.add_all([owner, member])
        db.flush()
        kb.user_id = owner.id
        db.add(kb)
        db.commit()

        resource = create_scim_group(
            SCIMGroupBody(
                externalId="group-legal",
                displayName="法务团队",
                members=[SCIMMember(value=member.id)],
                knowledgeBaseRoles=[SCIMKnowledgeRole(kbId=kb.id, access="editor")],
            ),
            db=db,
        )
        group_id = resource["id"]
        group = db.query(OrganizationGroup).filter_by(id=group_id).one()
        assert json.loads(group.members_json) == [member.id]
        access = db.query(GroupKnowledgeAccess).filter_by(group_id=group_id).one()
        assert access.kb_id == kb.id
        membership = db.query(KnowledgeBaseMember).filter_by(
            kb_id=kb.id, user_id=member.id
        ).one()
        assert membership.role == "editor"
        assert membership.source_group_id == group_id

        patch_scim_group(
            group_id,
            SCIMPatchBody(
                Operations=[
                    SCIMPatchOperation(
                        op="remove",
                        path="members",
                        value=[{"value": member.id}],
                    )
                ]
            ),
            db=db,
        )
        assert (
            db.query(KnowledgeBaseMember)
            .filter_by(kb_id=kb.id, user_id=member.id)
            .count()
            == 0
        )
    finally:
        db.close()


def test_oidc_callback_creates_session_and_updates_department(monkeypatch):
    monkeypatch.setenv("ZHIGE_AUTH_MODE", "team")
    monkeypatch.setenv("ZHIGE_OIDC_AUTHORIZATION_ENDPOINT", "https://idp.example/auth")
    monkeypatch.setenv("ZHIGE_OIDC_TOKEN_ENDPOINT", "https://idp.example/token")
    monkeypatch.setenv("ZHIGE_OIDC_USERINFO_ENDPOINT", "https://idp.example/userinfo")
    monkeypatch.setenv("ZHIGE_OIDC_CLIENT_ID", "zhige")
    monkeypatch.setenv("ZHIGE_OIDC_REDIRECT_URI", "https://zhige.example/api/v1/auth/oidc/callback")

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "access_token": "access",
                "email": "bob@example.com",
                "preferred_username": "bob",
                "department": "finance",
                "role": "editor",
            }

    monkeypatch.setattr(oidc.httpx, "post", lambda *args, **kwargs: Response())
    monkeypatch.setattr(oidc.httpx, "get", lambda *args, **kwargs: Response())
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/api/v1/auth/oidc/callback",
            "headers": [(b"cookie", b"zhige_oidc_state=expected-state")],
        }
    )
    db = _db()
    try:
        response = oidc.oidc_callback(
            request, code="code-1", state="expected-state", db=db
        )
        assert response.status_code == 302
        user = db.query(User).filter_by(email="bob@example.com").one()
        assert user.department == "finance"
        assert user.role == "editor"
        assert db.query(AuthSession).filter_by(user_id=user.id).count() == 1
        set_cookie = "\n".join(response.headers.getlist("set-cookie"))
        assert SESSION_COOKIE in set_cookie
        assert "HttpOnly" in set_cookie
    finally:
        db.close()
