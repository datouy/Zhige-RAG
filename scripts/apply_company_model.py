"""Attach hierarchy metadata to existing SavedAgent scopes.

No database migration is required: organization level, department code and
reporting line are stored under ``scope_json.organization``.  Re-running the
script is idempotent and preserves all other scope fields.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.company_operating_model import (
    MODEL_PATH,
    load_company_model,
    organization_snapshot,
    role_organization_metadata,
    validate_company_model,
)
from src.db.database import SessionLocal, init_db
from src.db.models import SavedAgent, User


def _load_json_object(raw: Optional[str]) -> Dict[str, Any]:
    try:
        payload = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _select_user(db, *, username: Optional[str], user_id: Optional[str]) -> User:
    query = db.query(User).filter(User.is_active.is_(True))
    user = query.filter(User.id == user_id).first() if user_id else None
    if user is None and username:
        user = query.filter(User.username == username).first()
    if user is None and not user_id and not username:
        user = query.filter(User.is_admin.is_(True)).order_by(User.created_at.asc()).first()
    if user is None:
        user = query.order_by(User.created_at.asc()).first()
    if user is None:
        raise ValueError("找不到可用于绑定数字员工的活动用户")
    return user


def apply_company_model(
    *, model_path: Path, username: Optional[str], user_id: Optional[str], dry_run: bool
) -> Dict[str, Any]:
    model = load_company_model(model_path)
    validation = validate_company_model(model)
    if not validation["ok"]:
        raise ValueError("公司模型校验失败: " + "; ".join(validation["errors"]))

    init_db()
    with SessionLocal() as db:
        user = _select_user(db, username=username, user_id=user_id)
        agents = (
            db.query(SavedAgent)
            .filter(SavedAgent.user_id == user.id)
            .order_by(SavedAgent.role_code.asc(), SavedAgent.created_at.asc())
            .all()
        )
        by_role: Dict[str, SavedAgent] = {}
        duplicates = []
        unknown_roles = []
        for agent in agents:
            role_code = str(agent.role_code or "").strip()
            if not role_code:
                continue
            if role_code in by_role:
                duplicates.append(role_code)
                continue
            by_role[role_code] = agent
        expected = {
            str(item.get("role_code") or "")
            for item in organization_snapshot(model)["roles"]
            if item.get("role_code")
        }
        missing = sorted(expected - set(by_role))
        unknown_roles = sorted(set(by_role) - expected)
        changed = []
        unchanged = []
        for role_code in sorted(expected & set(by_role)):
            agent = by_role[role_code]
            scope = _load_json_object(agent.scope_json)
            organization = role_organization_metadata(model, role_code)
            if scope.get("organization") == organization:
                unchanged.append(role_code)
                continue
            scope["organization"] = organization
            agent.scope_json = json.dumps(scope, ensure_ascii=False)
            changed.append(role_code)

        if dry_run:
            db.rollback()
        else:
            db.commit()
        return {
            "status": "dry_run" if dry_run else "applied",
            "model": validation,
            "user": {"id": user.id, "username": user.username},
            "updated": changed,
            "unchanged": unchanged,
            "missing_roles": missing,
            "duplicate_roles": sorted(set(duplicates)),
            "unknown_roles": unknown_roles,
        }


def main() -> int:
    parser = argparse.ArgumentParser(description="把公司层级与汇报关系写入数字员工岗位范围")
    parser.add_argument("model", nargs="?", default=str(MODEL_PATH))
    parser.add_argument("--username")
    parser.add_argument("--user-id")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--require-all",
        action="store_true",
        help="模型中的岗位未全部部署时返回失败；默认只报告缺口",
    )
    args = parser.parse_args()
    try:
        report = apply_company_model(
            model_path=Path(args.model),
            username=args.username,
            user_id=args.user_id,
            dry_run=args.dry_run,
        )
    except (ValueError, KeyError) as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False, indent=2))
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.require_all and (report["missing_roles"] or report["duplicate_roles"]):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
