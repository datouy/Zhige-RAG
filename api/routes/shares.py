"""Revocable public knowledge-base sharing and anonymous widget Q&A."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from api.deps import get_runtime_pipeline
from src.db.database import get_db
from src.db.models import KnowledgeBaseShare, User
from src.kb_service import KBError, get_accessible_kb
from src.middleware.identity import get_current_user
from src.product_surface import branding, public_base_url, widget_javascript
from src.rate_limit import limiter
from src.team_auth import require_editor


router = APIRouter()


_LOCAL_PATH_RE = re.compile(
    r"(?<![:/\w])(?:(?:[A-Za-z]:|\\\\[^\\/\r\n]+)[\\/]|/)"
    r"(?:[^\\/\r\n]+[\\/])+([^\\/\r\n]+)"
)


def _strip_local_paths(value: Any) -> str:
    """Replace absolute local paths with their basename without touching URLs."""
    return _LOCAL_PATH_RE.sub(lambda match: match.group(1), str(value or ""))


def _public_source_label(value: Any) -> str:
    """Keep public HTTP(S) URLs; reduce every other source to its basename."""
    raw = str(value or "").strip()
    parsed = urlparse(raw)
    if parsed.scheme.lower() in {"http", "https"} and parsed.netloc:
        return raw
    candidate = parsed.path if parsed.scheme and parsed.netloc else raw
    basename = candidate.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    return basename or "未知"


def _public_citation_sources(sources: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Strip local filesystem paths from anonymous-share citations."""
    public: List[Dict[str, Any]] = []
    for item in sources or []:
        citation = dict(item)
        source = str(citation.get("source") or "").strip()
        safe_source = _public_source_label(source)
        if source:
            citation["source"] = safe_source
            if citation.get("cite"):
                citation["cite"] = str(citation["cite"]).replace(
                    source, safe_source
                )
        for field in ("cite", "title"):
            if citation.get(field):
                citation[field] = _strip_local_paths(citation[field])
        public.append(citation)
    return public


class ShareCreateBody(BaseModel):
    name: str = Field("公开问答", min_length=1, max_length=80)
    expires_in_days: Optional[int] = Field(None, ge=1, le=3650)
    allowed_origins: List[str] = Field(default_factory=list, max_length=30)
    welcome_text: str = Field("欢迎咨询，我会只根据公开资料回答。", max_length=500)


class PublicAskBody(BaseModel):
    question: str = Field(..., min_length=1, max_length=2000)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _normalize_origins(values: List[str]) -> List[str]:
    result: List[str] = []
    for raw in values:
        value = str(raw or "").strip().rstrip("/")
        if not value or value == "*":
            raise HTTPException(status_code=422, detail="公开来源必须填写明确的 scheme 和 host")
        parsed = urlparse(value)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or parsed.path not in {"", "/"}
        ):
            raise HTTPException(status_code=422, detail=f"来源地址不合法: {value}")
        origin = f"{parsed.scheme}://{parsed.netloc}".lower()
        if origin not in result:
            result.append(origin)
    return result


def _share_public(row: KnowledgeBaseShare) -> Dict[str, Any]:
    return {
        "id": row.id,
        "kb_id": row.kb_id,
        "name": row.name,
        "token_prefix": row.token_prefix,
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
        "revoked_at": row.revoked_at.isoformat() if row.revoked_at else None,
        "allowed_origins": json.loads(row.allowed_origins_json or "[]"),
        "welcome_text": row.welcome_text,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def _active_share(db: Session, token: str) -> KnowledgeBaseShare:
    if not token or len(token) > 200:
        raise HTTPException(status_code=404, detail="分享链接不存在")
    now = datetime.utcnow()
    row = (
        db.query(KnowledgeBaseShare)
        .filter(
            KnowledgeBaseShare.token_hash == _token_hash(token),
            KnowledgeBaseShare.revoked_at.is_(None),
            or_(KnowledgeBaseShare.expires_at.is_(None), KnowledgeBaseShare.expires_at > now),
        )
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="分享链接不存在或已失效")
    return row


def _check_origin(row: KnowledgeBaseShare, request: Request) -> None:
    allowed = json.loads(row.allowed_origins_json or "[]")
    if not allowed:
        return
    origin = (request.headers.get("origin") or "").rstrip("/").lower()
    if origin not in allowed:
        raise HTTPException(status_code=403, detail="当前网站未被授权使用此分享")


@router.post("/api/v1/kbs/{kb_id}/shares", status_code=201, tags=["公开分享"])
def create_share(
    kb_id: str,
    body: ShareCreateBody,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    try:
        get_accessible_kb(db, current_user, kb_id, "editor")
    except KBError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    token = secrets.token_urlsafe(32)
    row = KnowledgeBaseShare(
        user_id=current_user.id,
        kb_id=kb_id,
        name=body.name.strip(),
        token_hash=_token_hash(token),
        token_prefix=token[:8],
        expires_at=(datetime.utcnow() + timedelta(days=body.expires_in_days))
        if body.expires_in_days
        else None,
        allowed_origins_json=json.dumps(_normalize_origins(body.allowed_origins)),
        welcome_text=body.welcome_text.strip(),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    base = public_base_url()
    return {
        **_share_public(row),
        "token": token,
        "token_notice": "分享链接只显示一次，服务端仅保存哈希。",
        "public_url": f"{base}/share/{token}" if base else f"/share/{token}",
        "widget_snippet": (
            f'<script src="{base}/widget.js" data-zhige-share="{token}"></script>'
            if base
            else f'<script src="/widget.js" data-zhige-share="{token}"></script>'
        ),
    }


@router.get("/api/v1/kbs/{kb_id}/shares", tags=["公开分享"])
def list_shares(
    kb_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    try:
        get_accessible_kb(db, current_user, kb_id, "editor")
    except KBError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    rows = (
        db.query(KnowledgeBaseShare)
        .filter(KnowledgeBaseShare.kb_id == kb_id, KnowledgeBaseShare.user_id == current_user.id)
        .order_by(KnowledgeBaseShare.created_at.desc())
        .all()
    )
    return {"shares": [_share_public(row) for row in rows], "total": len(rows)}


@router.delete("/api/v1/shares/{share_id}", tags=["公开分享"])
def revoke_share(
    share_id: str,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    row = (
        db.query(KnowledgeBaseShare)
        .filter(
            KnowledgeBaseShare.id == share_id,
            KnowledgeBaseShare.user_id == current_user.id,
        )
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="分享不存在")
    row.revoked_at = datetime.utcnow()
    db.commit()
    return {"id": share_id, "revoked": True}


@router.get("/api/v1/public/shares/{token}", tags=["公开分享"])
def public_share_config(token: str, request: Request, db: Session = Depends(get_db)):
    row = _active_share(db, token)
    _check_origin(row, request)
    owner = db.get(User, row.user_id)
    if owner is None:
        raise HTTPException(status_code=404, detail="分享链接不存在或已失效")
    kb = get_accessible_kb(db, owner, row.kb_id, "viewer")[0]
    return {
        "name": row.name,
        "welcome_text": row.welcome_text,
        "knowledge_base": {"id": kb.id, "name": kb.name, "description": kb.description},
        "brand": branding(),
        "capabilities": {"ask": True, "widget": True, "sources": True},
    }


@router.post("/api/v1/public/shares/{token}/ask", tags=["公开分享"])
@limiter.limit("30/minute")
def public_share_ask(
    token: str,
    body: PublicAskBody,
    request: Request,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    row = _active_share(db, token)
    _check_origin(row, request)
    owner = db.get(User, row.user_id)
    if owner is None:
        raise HTTPException(status_code=404, detail="分享链接不存在或已失效")
    try:
        kb = get_accessible_kb(db, owner, row.kb_id, "viewer")[0]
        kb_ctx = {
            "id": kb.id,
            "name": kb.name,
            "collection_name": kb.collection_name,
            "owner_id": kb.user_id,
            "access_role": "viewer",
        }
        pipeline = get_runtime_pipeline(user_id=kb.user_id, kb=kb_ctx)
        result = pipeline.answer(
            body.question.strip(),
            top_k=5,
            # Anonymous share visitors must never inherit the workspace
            # owner's long-term memories or personalize the shared assistant.
            user_id=None,
            # Anonymous visitors only receive documents explicitly marked
            # public with ACL ``*``. Department-specific ACLs never qualify.
            allowed_groups=["*"],
        )
    except Exception as exc:  # noqa: BLE001
        from src.utils import get_logger

        get_logger("public_share").warning("公开分享问答失败: %s", exc, exc_info=True)
        raise HTTPException(status_code=503, detail="知识库问答暂时不可用") from exc
    return {
        "answer": result.answer,
        "sources": _public_citation_sources(result.sources),
        "verification": result.verification,
        "share": row.token_prefix,
    }


@router.get("/widget.js", include_in_schema=False)
def widget_loader() -> Response:
    return Response(
        widget_javascript(),
        media_type="application/javascript; charset=utf-8",
        headers={"Cache-Control": "public, max-age=300"},
    )


@router.get("/api/v1/public/branding", tags=["公开分享"])
def public_branding() -> Dict[str, Any]:
    return branding()


@router.get("/share/{token}", include_in_schema=False)
def public_share_page(token: str) -> FileResponse:
    del token
    page = Path(__file__).resolve().parents[2] / "ui" / "web" / "share.html"
    return FileResponse(page, media_type="text/html; charset=utf-8")


__all__ = ["router"]
