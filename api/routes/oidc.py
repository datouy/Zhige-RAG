"""Minimal OIDC authorization-code SSO for team deployments.

The callback exchanges a short-lived code at the configured token endpoint and
reads claims from the provider's userinfo endpoint. The provider, not this app,
owns password authentication. If OIDC variables are absent the routes return
503 and existing local/team-password login remains unchanged.
"""
from __future__ import annotations

import os
import re
import secrets
from typing import Any, Dict
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

from src.db.database import get_db
from src.db.models import User
from src.team_auth import SESSION_COOKIE, create_auth_session, normalize_role, team_mode


router = APIRouter()
_STATE_COOKIE = "zhige_oidc_state"


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _settings() -> Dict[str, str]:
    values = {
        "authorization_endpoint": _env("ZHIGE_OIDC_AUTHORIZATION_ENDPOINT"),
        "token_endpoint": _env("ZHIGE_OIDC_TOKEN_ENDPOINT"),
        "userinfo_endpoint": _env("ZHIGE_OIDC_USERINFO_ENDPOINT"),
        "client_id": _env("ZHIGE_OIDC_CLIENT_ID"),
        "client_secret": _env("ZHIGE_OIDC_CLIENT_SECRET"),
        "redirect_uri": _env("ZHIGE_OIDC_REDIRECT_URI"),
        "scopes": _env("ZHIGE_OIDC_SCOPES", "openid profile email"),
        "role_claim": _env("ZHIGE_OIDC_ROLE_CLAIM", "role"),
        "department_claim": _env("ZHIGE_OIDC_DEPARTMENT_CLAIM", "department"),
    }
    required = ("authorization_endpoint", "token_endpoint", "userinfo_endpoint", "client_id", "redirect_uri")
    if not team_mode() or any(not values[key] for key in required):
        raise HTTPException(status_code=503, detail="OIDC SSO 未配置或未启用团队模式")
    return values


def _cookie_secure() -> bool:
    return _env("ZHIGE_COOKIE_SECURE", "0").lower() in {"1", "true", "yes", "on"}


@router.get("/api/v1/auth/oidc/login", tags=["团队认证"])
def oidc_login() -> RedirectResponse:
    cfg = _settings()
    state = secrets.token_urlsafe(32)
    query = urlencode(
        {
            "response_type": "code",
            "client_id": cfg["client_id"],
            "redirect_uri": cfg["redirect_uri"],
            "scope": cfg["scopes"],
            "state": state,
        }
    )
    separator = "&" if "?" in cfg["authorization_endpoint"] else "?"
    response = RedirectResponse(cfg["authorization_endpoint"] + separator + query, status_code=302)
    response.set_cookie(
        _STATE_COOKIE,
        state,
        max_age=600,
        httponly=True,
        secure=_cookie_secure(),
        samesite="lax",
        path="/api/v1/auth/oidc",
    )
    return response


def _username(claims: Dict[str, Any]) -> str:
    email = str(claims.get("email") or "").strip().lower()
    candidate = str(
        claims.get("preferred_username")
        or claims.get("username")
        or email.split("@", 1)[0]
        or claims.get("sub")
        or ""
    ).strip()
    candidate = re.sub(r"[^A-Za-z0-9_.@-]", "_", candidate)[:50]
    return candidate or f"oidc_{secrets.token_hex(4)}"


@router.get("/api/v1/auth/oidc/callback", tags=["团队认证"])
def oidc_callback(
    request: Request,
    code: str = "",
    state: str = "",
    db: Session = Depends(get_db),
):
    cfg = _settings()
    expected_state = request.cookies.get(_STATE_COOKIE, "")
    if not code or not state or not expected_state or not secrets.compare_digest(state, expected_state):
        raise HTTPException(status_code=400, detail="OIDC 回调 state 或 code 无效")
    token_body = {
        "grant_type": "authorization_code",
        "code": code,
        "client_id": cfg["client_id"],
        "redirect_uri": cfg["redirect_uri"],
    }
    if cfg.get("client_secret"):
        token_body["client_secret"] = cfg["client_secret"]
    try:
        token_res = httpx.post(cfg["token_endpoint"], data=token_body, timeout=20.0)
        token_res.raise_for_status()
        token_payload = token_res.json()
        access_token = str(token_payload.get("access_token") or "")
        if not access_token:
            raise ValueError("missing access_token")
        userinfo_res = httpx.get(
            cfg["userinfo_endpoint"],
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=20.0,
        )
        userinfo_res.raise_for_status()
        claims = userinfo_res.json()
        if not isinstance(claims, dict):
            raise ValueError("invalid userinfo")
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail="OIDC 身份提供方响应失败") from exc

    username = _username(claims)
    email = str(claims.get("email") or f"{username}@directory.local").strip().lower()
    sample = db.query(User).filter(User.email == email).first()
    if sample is not None:
        username = sample.username
    user = sample or db.query(User).filter(User.username == username).first()
    department = str(claims.get(cfg["department_claim"]) or "")[:100]
    role = normalize_role(str(claims.get(cfg["role_claim"]) or "viewer"))
    if user is None:
        user = User(
            username=username,
            email=email,
            department=department,
            role=role,
            is_admin=role == "admin",
            is_active=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
    else:
        if not user.is_active:
            raise HTTPException(status_code=403, detail="账号已停用")
        # Directory claims update organization metadata; an existing local admin
        # is not demoted accidentally by a provider missing a role claim.
        if department:
            user.department = department
        if claims.get(cfg["role_claim"]):
            user.role = role
            user.is_admin = role == "admin"
        db.commit()
    raw_token, _ = create_auth_session(
        db, user, user_agent=request.headers.get("user-agent") or "oidc"
    )
    response = RedirectResponse("/", status_code=302)
    response.delete_cookie(_STATE_COOKIE, path="/api/v1/auth/oidc")
    response.set_cookie(
        SESSION_COOKIE,
        raw_token,
        max_age=7 * 24 * 3600,
        httponly=True,
        secure=_cookie_secure(),
        samesite="lax",
    )
    return response


@router.get("/api/v1/auth/oidc/capabilities", tags=["团队认证"])
def oidc_capabilities() -> JSONResponse:
    configured = bool(_env("ZHIGE_OIDC_AUTHORIZATION_ENDPOINT")) and bool(_env("ZHIGE_OIDC_CLIENT_ID"))
    return JSONResponse({"enabled": configured and team_mode(), "login_url": "/api/v1/auth/oidc/login"})


__all__ = ["router"]
