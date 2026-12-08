"""OIDC and SAML login endpoints for team deployments."""
from __future__ import annotations

import os
from typing import Any, Dict
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Query, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from src.db.database import get_db
from src.db.models import User
from src.middleware.audit import AuditAction, get_audit_logger
from src.sso_service import (
    SSOError,
    oidc_begin,
    oidc_complete,
    provider_catalog,
    safe_relay,
    saml_begin,
    saml_complete,
)
from src.team_auth import (
    SESSION_COOKIE,
    auth_mode,
    create_auth_session,
    team_mode,
)


router = APIRouter(prefix="/api/v1/auth/sso", tags=["SSO"])


def _require_team() -> None:
    if not team_mode():
        raise SSOError("SSO 仅在团队模式启用", 409)


def _cookie_secure() -> bool:
    return os.getenv("ZHIGE_COOKIE_SECURE", "0").strip().lower() in {"1", "true", "yes", "on"}


def _session_cookie(response: Response, token: str) -> None:
    days = max(1, int(os.getenv("ZHIGE_SESSION_DAYS", "7")))
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=days * 86400,
        httponly=True,
        secure=_cookie_secure(),
        samesite="lax",
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"


def _redirect_error(relay: str, message: str) -> RedirectResponse:
    separator = "&" if "?" in relay else "?"
    return RedirectResponse(
        relay + separator + "sso_error=" + quote(message[:300], safe=""),
        status_code=303,
        headers={"Cache-Control": "no-store"},
    )


def _sign_in(db: Session, request: Request, response: Response, user: User) -> None:
    token, _ = create_auth_session(db, user, user_agent=request.headers.get("user-agent"))
    _session_cookie(response, token)
    try:
        get_audit_logger().log(
            AuditAction.CONFIG_CHANGE,
            user_id=user.id,
            resource="sso:login",
            details={"auth_mode": auth_mode()},
            db=db,
        )
    except Exception:
        pass


@router.get("/providers")
def providers() -> Dict[str, Any]:
    return {"providers": provider_catalog() if team_mode() else [], "team_mode": team_mode()}


@router.get("/oidc/start")
def oidc_start(relay: str = Query("/", max_length=1000), db: Session = Depends(get_db)) -> RedirectResponse:
    _require_team()
    return RedirectResponse(oidc_begin(db, safe_relay(relay)), status_code=302, headers={"Cache-Control": "no-store"})


@router.get("/oidc/callback")
def oidc_callback(
    code: str = Query("", max_length=8192),
    state: str = Query("", min_length=20, max_length=512),
    request: Request = None,  # type: ignore[assignment]
    db: Session = Depends(get_db),
) -> Response:
    _require_team()
    relay = "/"
    try:
        if not code:
            raise SSOError("OIDC 回调缺少授权码")
        user, relay = oidc_complete(db, code, state)
        response = RedirectResponse(relay, status_code=303, headers={"Cache-Control": "no-store"})
        assert request is not None
        _sign_in(db, request, response, user)
        return response
    except SSOError as exc:
        return _redirect_error(relay, str(exc.detail))


@router.get("/saml/start")
def saml_start(relay: str = Query("/", max_length=1000), db: Session = Depends(get_db)) -> RedirectResponse:
    _require_team()
    return RedirectResponse(saml_begin(db, safe_relay(relay)), status_code=302, headers={"Cache-Control": "no-store"})


@router.post("/saml/acs")
def saml_acs(
    request: Request,
    SAMLResponse: str = Form("", max_length=3000000),
    RelayState: str = Form("", min_length=20, max_length=512),
    db: Session = Depends(get_db),
) -> Response:
    _require_team()
    relay = "/"
    try:
        if not SAMLResponse:
            raise SSOError("SAML 回调缺少 SAMLResponse")
        user, relay = saml_complete(db, SAMLResponse, RelayState)
        response = RedirectResponse(relay, status_code=303, headers={"Cache-Control": "no-store"})
        _sign_in(db, request, response, user)
        return response
    except SSOError as exc:
        return _redirect_error(relay, str(exc.detail))


__all__ = ["router"]
