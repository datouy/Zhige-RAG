"""Functional organization overview for digital employees."""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from src.db.database import get_db
from src.db.models import User
from src.organization_service import organization_overview
from src.team_auth import require_viewer


router = APIRouter()


@router.get("/api/v1/organization", tags=["职能组织数字员工"])
def api_get_organization(
    current_user: User = Depends(require_viewer),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Return the company hierarchy, live staffing, KBs and company runs."""
    return organization_overview(db, current_user)


__all__ = ["router"]
