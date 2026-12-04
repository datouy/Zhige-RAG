"""CRUD and execution endpoints for visual Agent workflows."""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from api.deps import get_runtime_config, get_runtime_pipeline
from api.routes.chat import _allowed_groups
from src.db.database import get_db
from src.db.models import AgentWorkflow, User
from src.kb_service import KBError, get_accessible_kb
from src.middleware.identity import get_current_user
from src.team_auth import require_editor
from src.workflow_service import (
    WorkflowValidationError,
    execute_workflow,
    validate_workflow,
)


router = APIRouter()


class WorkflowBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    kb_id: str = Field(..., min_length=1, max_length=36)
    description: str = Field("", max_length=500)
    definition: Dict[str, Any]
    enabled: bool = True


class WorkflowRunBody(BaseModel):
    input: str = Field(..., min_length=1, max_length=20000)


def _public(row: AgentWorkflow, include_definition: bool = True) -> Dict[str, Any]:
    try:
        definition = json.loads(row.definition_json or "{}")
    except (TypeError, ValueError):
        definition = {}
    payload = {
        "id": row.id,
        "kb_id": row.kb_id,
        "name": row.name,
        "description": row.description or "",
        "version": int(row.version or 1),
        "enabled": bool(row.enabled),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }
    if include_definition:
        payload["definition"] = definition
    return payload


def _owned(db: Session, user_id: str, workflow_id: str) -> AgentWorkflow:
    row = (
        db.query(AgentWorkflow)
        .filter(AgentWorkflow.id == workflow_id, AgentWorkflow.user_id == user_id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="工作流不存在")
    return row


@router.get("/api/v1/workflows", tags=["工作流"])
def list_workflows(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    rows = (
        db.query(AgentWorkflow)
        .filter(AgentWorkflow.user_id == current_user.id)
        .order_by(AgentWorkflow.updated_at.desc())
        .all()
    )
    return {"workflows": [_public(row) for row in rows], "total": len(rows)}


@router.post("/api/v1/workflows", status_code=201, tags=["工作流"])
def create_workflow(
    body: WorkflowBody,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    try:
        get_accessible_kb(db, current_user, body.kb_id, "editor")
        definition = validate_workflow(body.definition)
    except (KBError, WorkflowValidationError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    row = AgentWorkflow(
        user_id=current_user.id,
        kb_id=body.kb_id,
        name=body.name.strip(),
        description=body.description.strip(),
        definition_json=json.dumps(definition, ensure_ascii=False),
        enabled=body.enabled,
    )
    db.add(row)
    try:
        db.commit()
        db.refresh(row)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="工作流名称已存在") from exc
    return _public(row)


@router.patch("/api/v1/workflows/{workflow_id}", tags=["工作流"])
def update_workflow(
    workflow_id: str,
    body: WorkflowBody,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    row = _owned(db, current_user.id, workflow_id)
    try:
        get_accessible_kb(db, current_user, body.kb_id, "editor")
        definition = validate_workflow(body.definition)
    except (KBError, WorkflowValidationError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    row.name = body.name.strip()
    row.description = body.description.strip()
    row.kb_id = body.kb_id
    row.definition_json = json.dumps(definition, ensure_ascii=False)
    row.enabled = body.enabled
    row.version = int(row.version or 1) + 1
    row.updated_at = datetime.utcnow()
    try:
        db.commit()
        db.refresh(row)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="工作流名称已存在") from exc
    return _public(row)


@router.delete("/api/v1/workflows/{workflow_id}", tags=["工作流"])
def delete_workflow(
    workflow_id: str,
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    row = _owned(db, current_user.id, workflow_id)
    db.delete(row)
    db.commit()
    return {"deleted": workflow_id}


@router.post("/api/v1/workflows/{workflow_id}/run", tags=["工作流"])
def run_workflow(
    workflow_id: str,
    body: WorkflowRunBody,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    row = _owned(db, current_user.id, workflow_id)
    if not row.enabled:
        raise HTTPException(status_code=409, detail="工作流已停用")
    try:
        kb = get_accessible_kb(db, current_user, row.kb_id, "viewer")[0]
        kb_ctx = {
            "id": kb.id,
            "name": kb.name,
            "collection_name": kb.collection_name,
            "owner_id": kb.user_id,
            "access_role": "viewer",
        }
        definition = json.loads(row.definition_json or "{}")
    except (KBError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    pipeline = get_runtime_pipeline(user_id=kb.user_id, kb=kb_ctx)
    try:
        result = execute_workflow(
            definition,
            input_text=body.input.strip(),
            pipeline=pipeline,
            user_id=kb.user_id,
            allowed_groups=_allowed_groups(current_user) or ["*"],
        )
    except WorkflowValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "workflow_id": row.id,
        "version": int(row.version or 1),
        "kb_id": row.kb_id,
        **result,
    }


__all__ = ["router"]
