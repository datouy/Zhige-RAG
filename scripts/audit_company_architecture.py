"""Audit the persisted employee hierarchy, role files and department KBs."""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.audit_digital_employee import audit_employee
from scripts.provision_digital_employee import _load_role, _select_user
from src.company_operating_model import (
    MODEL_PATH,
    load_company_model,
    organization_snapshot,
    role_organization_metadata,
    validate_company_model,
)
from src.db.database import SessionLocal, init_db
from src.db.models import KnowledgeBase, SavedAgent


ROLE_DIR = ROOT / "config" / "digital_employees"
KNOWLEDGE_DIR = ROOT / "config" / "digital_employee_knowledge"


def _json_object(raw: Optional[str]) -> Dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def audit_company_architecture(
    *,
    model_path: Path,
    username: Optional[str],
    user_id: Optional[str],
    require_knowledge: bool = False,
) -> Dict[str, Any]:
    model = load_company_model(model_path)
    model_report = validate_company_model(model)
    errors: List[str] = list(model_report["errors"])
    warnings: List[str] = list(model_report["warnings"])
    snapshot = organization_snapshot(model)
    roles = {str(item["role_code"]): item for item in snapshot["roles"]}
    departments = {
        str(item["code"]): dict(item) for item in model.get("departments") or []
    }

    config_reports: List[Dict[str, Any]] = []
    for role_code in sorted(roles):
        path = ROLE_DIR / f"{role_code.replace('-', '_')}.json"
        if not path.exists():
            errors.append(f"角色配置缺失: {path.relative_to(ROOT)}")
            continue
        try:
            config = _load_role(path)
        except Exception as exc:  # noqa: BLE001 - report every broken file
            errors.append(f"角色配置无效 {path.name}: {exc}")
            continue
        role = roles[role_code]
        department_code = str(role.get("department_code") or role.get("department") or "")
        expected_kb = f"{departments[department_code]['name']}知识库"
        if config.get("role_code") != role_code:
            errors.append(f"角色配置编码不一致: {path.name}")
        if config.get("department") != department_code:
            errors.append(f"{role_code} 部门编码不是 {department_code}")
        if config.get("kb_name") != expected_kb:
            errors.append(f"{role_code} 未绑定 {expected_kb}")
        organization = _json_object(json.dumps(config.get("scope") or {})).get("organization")
        expected_organization = role_organization_metadata(model, role_code)
        if organization != expected_organization:
            errors.append(f"{role_code} 配置中的组织关系与公司模型不一致")
        config_reports.append(
            {
                "role_code": role_code,
                "path": str(path.relative_to(ROOT)),
                "department": department_code,
                "kb_name": expected_kb,
            }
        )

    knowledge_files: Dict[str, List[str]] = {}
    for code in departments:
        paths = sorted((KNOWLEDGE_DIR / code).glob("*.md"))
        knowledge_files[code] = [str(path.relative_to(ROOT)) for path in paths]
        if len(paths) < 3:
            errors.append(f"部门 {code} 知识资料少于 3 份")

    init_db()
    db = SessionLocal()
    try:
        user = _select_user(db, username=username, user_id=user_id)
        agents = db.query(SavedAgent).filter(SavedAgent.user_id == user.id).all()
        department_kbs = {
            code: (
                db.query(KnowledgeBase)
                .filter(
                    KnowledgeBase.user_id == user.id,
                    KnowledgeBase.name == f"{department['name']}知识库",
                )
                .first()
            )
            for code, department in departments.items()
        }
        by_role: Dict[str, SavedAgent] = {}
        duplicates: List[str] = []
        for agent in agents:
            role_code = str(agent.role_code or "").strip()
            if role_code not in roles:
                continue
            if role_code in by_role:
                duplicates.append(role_code)
            else:
                by_role[role_code] = agent
        missing_roles = sorted(set(roles) - set(by_role))
        if duplicates:
            errors.append("数据库存在重复岗位: " + ", ".join(sorted(set(duplicates))))
        if missing_roles:
            errors.append("数据库缺少岗位: " + ", ".join(missing_roles))

        unmodeled = sorted(
            {
                str(agent.role_code or agent.name)
                for agent in agents
                if str(agent.role_code or "").strip() not in roles
            }
        )
        if unmodeled:
            warnings.append(
                "存在未纳入公司模型的既有 Agent（保留历史，不应为 active）: "
                + ", ".join(unmodeled)
            )
        active_unmodeled = [
            agent.name
            for agent in agents
            if str(agent.role_code or "").strip() not in roles
            and agent.status == "active"
        ]
        if active_unmodeled:
            errors.append(
                "模型外旧 Agent 仍为 active: " + ", ".join(sorted(active_unmodeled))
            )

        agent_reports: List[Dict[str, Any]] = []
        for role_code, agent in sorted(by_role.items()):
            role = roles[role_code]
            department_code = str(
                role.get("department_code") or role.get("department") or ""
            )
            organization = _json_object(agent.scope_json).get("organization")
            if organization != role_organization_metadata(model, role_code):
                errors.append(f"数据库岗位 {role_code} 的组织关系与模型不一致")
            if agent.status != "active":
                errors.append(f"数据库岗位 {role_code} 不是 active 状态")
            if agent.department != department_code:
                errors.append(f"数据库岗位 {role_code} 的部门字段不一致")
            expected_kb = department_kbs.get(department_code)
            if expected_kb is None or agent.kb_id != expected_kb.id:
                errors.append(f"数据库岗位 {role_code} 未绑定本部门知识库")
            role_audit = audit_employee(db, agent)
            if role_audit["status"] != "ready":
                errors.append(
                    f"岗位 {role_code} 运行配置未就绪: "
                    + ", ".join(
                        item["name"] for item in role_audit["checks"] if not item["ok"]
                    )
                )
            agent_reports.append(
                {
                    "role_code": role_code,
                    "agent_id": agent.id,
                    "name": agent.name,
                    "department": agent.department,
                    "status": agent.status,
                    "audit": role_audit["status"],
                }
            )

        kb_reports: List[Dict[str, Any]] = []
        for code, department in sorted(departments.items()):
            name = f"{department['name']}知识库"
            kb = department_kbs.get(code)
            if kb is None:
                errors.append(f"缺少部门知识库: {name}")
                continue
            if require_knowledge and (kb.doc_count < 3 or kb.chunk_count <= 0):
                errors.append(
                    f"知识库 {name} 尚未完成种子资料入库: docs={kb.doc_count}, chunks={kb.chunk_count}"
                )
            role_count = sum(
                1
                for agent in by_role.values()
                if agent.department == code
            )
            kb_reports.append(
                {
                    "code": code,
                    "name": kb.name,
                    "kb_id": kb.id,
                    "department": code,
                    "role_count": role_count,
                    "doc_count": int(kb.doc_count or 0),
                    "chunk_count": int(kb.chunk_count or 0),
                }
            )

        return {
            "status": "ready" if not errors else "failed",
            "company": (model.get("company") or {}).get("name"),
            "user": {"id": user.id, "username": user.username},
            "expected_roles": len(roles),
            "persisted_roles": len(by_role),
            "role_counts": dict(Counter(str(item["level"]) for item in roles.values())),
            "config_files": len(config_reports),
            "knowledge_files": sum(len(items) for items in knowledge_files.values()),
            "missing_roles": missing_roles,
            "unmodeled_agents": unmodeled,
            "errors": errors,
            "warnings": warnings,
            "roles": agent_reports,
            "knowledge_bases": kb_reports,
        }
    finally:
        db.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="审计公司数字员工架构与部门知识库")
    parser.add_argument("--model", default=str(MODEL_PATH))
    parser.add_argument("--username")
    parser.add_argument("--user-id")
    parser.add_argument("--require-knowledge", action="store_true")
    args = parser.parse_args()
    report = audit_company_architecture(
        model_path=Path(args.model).resolve(),
        username=args.username,
        user_id=args.user_id,
        require_knowledge=args.require_knowledge,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "ready" else 1


if __name__ == "__main__":
    raise SystemExit(main())
