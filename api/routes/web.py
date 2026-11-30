"""Public-web search endpoints backed by a self-hosted OpenSERP sidecar."""
from __future__ import annotations

import time
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from api.deps import get_runtime_config
from api.routes.chat import _resolve_kb
from src.db.database import get_db
from src.db.models import DocumentRecord, User
from src.middleware.identity import get_current_user
from src.monitoring.metrics import metrics_collector
from src.rate_limit import limiter
from src.web_search import (
    WebSearchError,
    normalize_result_url,
    search_web,
    service_status,
)

router = APIRouter()


class WebSearchBody(BaseModel):
    query: str = Field(..., min_length=1, max_length=200, description="全网搜索关键词")
    engine: str = Field("auto", max_length=20, description="auto 或单个搜索引擎")
    limit: int = Field(10, ge=1, le=20, description="返回候选数量")
    kb_id: str | None = Field(None, description="用于标记候选是否已经入库")


@router.get("/api/v1/web/search/status", tags=["网页搜索"])
async def web_search_status(
    current_user: User = Depends(get_current_user),
) -> Dict[str, Any]:
    """Report OpenSERP availability without exposing credentials."""
    del current_user
    return service_status(get_runtime_config())


@router.post("/api/v1/web/search", tags=["网页搜索"])
@limiter.limit("20/minute")
async def web_search(
    request: Request,
    body: WebSearchBody,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Search the public web and mark results already present in the target KB."""
    del request
    started = time.perf_counter()
    cfg = get_runtime_config()
    kb = _resolve_kb(
        current_user,
        cfg,
        body.kb_id,
        required_role="viewer",
        quota_scope="search",
    )
    try:
        payload = search_web(cfg, query=body.query, engine=body.engine, limit=body.limit)
    except WebSearchError as exc:
        metrics_collector.record_request(
            "POST", "/api/v1/web/search", exc.status_code, time.perf_counter() - started
        )
        raise HTTPException(
            status_code=exc.status_code,
            detail=str(exc),
            headers={"X-Zhige-Error-Code": exc.code},
        ) from exc

    urls = [item["url"] for item in payload["results"]]
    existing = set()
    if urls:
        rows = (
            db.query(DocumentRecord.source)
            .filter(
                DocumentRecord.user_id == kb["owner_id"],
                DocumentRecord.kb_id == kb["id"],
                DocumentRecord.source.in_(urls),
            )
            .all()
        )
        existing = {normalize_result_url(row[0]) for row in rows if row and row[0]}
    for item in payload["results"]:
        item["already_imported"] = item["url"] in existing

    metrics_collector.record_request(
        "POST", "/api/v1/web/search", 200, time.perf_counter() - started
    )
    return {
        "provider": "openserp",
        "query": body.query.strip(),
        "engine": body.engine,
        "kb_id": kb["id"],
        "results": payload["results"],
        "count": len(payload["results"]),
        "meta": payload["meta"],
    }
