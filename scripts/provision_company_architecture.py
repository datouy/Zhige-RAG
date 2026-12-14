"""Provision the complete digital company and seed each department KB.

The command first regenerates role declarations from the operating model and
role catalogue, then provisions every role through the existing audited path.
Existing employees are updated in place by employee name; no duplicate role is
created.  Department knowledge starter packs are ingested into isolated KBs.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from api.deps import get_runtime_config, get_splitter
from scripts.apply_company_model import apply_company_model
from scripts.build_company_employee_architecture import (
    CATALOG_PATH,
    KNOWLEDGE_OUTPUT_DIR,
    ROLE_OUTPUT_DIR,
    build_architecture,
)
from scripts.provision_digital_employee import _select_user, provision
from src.company_operating_model import MODEL_PATH, load_company_model, organization_snapshot
from src.data_quality import run_data_pipeline
from src.db.database import SessionLocal, init_db
from src.db.models import KnowledgeBase, SavedAgent, User
from src.document_loader import Document
from src.factories import TenantAwareFactory


def _department_specs(model: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {
        str(item["code"]): dict(item)
        for item in model.get("departments") or []
        if item.get("code")
    }


def _mark_department_kbs(
    db, *, user: User, departments: Dict[str, Dict[str, Any]]
) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for code, department in departments.items():
        name = f"{department['name']}知识库"
        kb = (
            db.query(KnowledgeBase)
            .filter(KnowledgeBase.user_id == user.id, KnowledgeBase.name == name)
            .first()
        )
        if kb is None:
            raise ValueError(f"岗位部署后仍缺少部门知识库: {name}")
        kb.description = f"{department['name']}数字员工专属知识库：{department['mission']}"
        rows.append({"id": kb.id, "code": code, "name": kb.name})
    db.commit()
    return rows


def _retire_unmodeled_agents(
    db,
    *,
    user: User,
    expected_roles: set[str],
    dry_run: bool,
) -> List[Dict[str, Any]]:
    """Retire legacy agents without deleting their history or knowledge."""
    rows: List[Dict[str, Any]] = []
    agents = db.query(SavedAgent).filter(SavedAgent.user_id == user.id).all()
    for agent in agents:
        role_code = str(agent.role_code or "").strip()
        if role_code in expected_roles or agent.status == "retired":
            continue
        try:
            scope = json.loads(agent.scope_json or "{}")
        except (TypeError, ValueError):
            scope = {}
        if not isinstance(scope, dict):
            scope = {}
        scope["lifecycle"] = {
            "status": "retired",
            "reason": "不在当前 COMPANY_OPERATING_MODEL 的 38 个正式岗位中",
        }
        agent.scope_json = json.dumps(scope, ensure_ascii=False)
        agent.status = "retired"
        rows.append(
            {
                "id": agent.id,
                "name": agent.name,
                "role_code": role_code or None,
                "status": "dry_run_retired" if dry_run else "retired",
            }
        )
    if dry_run:
        db.rollback()
    else:
        db.commit()
    return rows


def seed_company_knowledge(
    *,
    username: Optional[str],
    user_id: Optional[str],
    knowledge_dir: Path,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Ingest the generated markdown starter packs into department KBs."""
    model = load_company_model()
    departments = _department_specs(model)
    init_db()
    db = SessionLocal()
    try:
        user = _select_user(db, username=username, user_id=user_id)
        kbs = {
            code: db.query(KnowledgeBase)
            .filter(
                KnowledgeBase.user_id == user.id,
                KnowledgeBase.name == f"{department['name']}知识库",
            )
            .first()
            for code, department in departments.items()
        }
        missing = sorted(code for code, kb in kbs.items() if kb is None)
        if missing:
            raise ValueError("缺少部门知识库: " + ", ".join(missing))
        cfg = dict(get_runtime_config())
        splitter = get_splitter(cfg)
        department_reports: List[Dict[str, Any]] = []
        for code, department in departments.items():
            kb = kbs[code]
            assert kb is not None
            paths = sorted((knowledge_dir / code).glob("*.md"))
            if not paths:
                raise ValueError(f"部门 {code} 没有知识库资料")
            docs = [
                Document(
                    page=1,
                    content=path.read_text(encoding="utf-8"),
                    metadata={
                        "source": f"company-kb/{code}/{path.name}",
                        "filepath": str(path),
                        "title": path.stem,
                        "ext": ".md",
                        "doc_status": "active",
                        "acl": cfg.get("data_quality", {}).get("default_acl", "*"),
                        "department": code,
                        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "kb_id": kb.id,
                    },
                )
                for path in paths
            ]
            chunks, report = run_data_pipeline(docs, cfg, splitter, decision_provider=None)
            if not chunks:
                raise ValueError(f"部门 {code} 知识资料未通过入库门禁: {report.get('gate', {})}")
            for chunk in chunks:
                chunk.metadata["kb_id"] = kb.id
                chunk.metadata["content_hash"] = chunk.metadata.get("content_hash") or hashlib.sha256(
                    chunk.page_content.encode("utf-8")
                ).hexdigest()
            report["actor_id"] = user.id
            report["change_note"] = "部署 COMPANY_OPERATING_MODEL 的部门知识基线"
            report["snapshot_version"] = True
            report["docs"] = len(docs)
            department_reports.append(
                {
                    "code": code,
                    "kb_id": kb.id,
                    "files": [path.name for path in paths],
                    "documents": len(docs),
                    "chunks": len(chunks),
                    "status": "dry_run" if dry_run else "pending_upsert",
                }
            )
            if dry_run:
                continue

            from api.routes.chat import _commit_ingestion_metadata

            store = TenantAwareFactory.get_chroma_store_by_name(kb.collection_name, cfg)
            sources = [f"company-kb/{code}/{path.name}" for path in paths]
            inserted = store.replace_chunks_for_sources(
                chunks,
                sources,
                lambda: _commit_ingestion_metadata(user.id, chunks, report, kb.id),
            )
            department_reports[-1]["status"] = "seeded"
            department_reports[-1]["ingested"] = int(inserted)
        if dry_run:
            db.rollback()
        return {
            "status": "dry_run" if dry_run else "seeded",
            "user": {"id": user.id, "username": user.username},
            "departments": department_reports,
        }
    finally:
        db.close()


def provision_company(
    *,
    username: Optional[str],
    user_id: Optional[str],
    repository_root: Path,
    model_path: Path,
    catalog_path: Path,
    knowledge_dir: Path,
    skip_mcp: bool = True,
    seed_knowledge: bool = True,
    retire_unmodeled: bool = True,
    dry_run: bool = False,
) -> Dict[str, Any]:
    architecture = build_architecture(
        model_path=model_path,
        catalog_path=catalog_path,
        output_dir=ROLE_OUTPUT_DIR,
        knowledge_dir=knowledge_dir,
    )
    model = load_company_model(model_path)
    expected_roles = [
        str(item.get("role_code") or "")
        for item in organization_snapshot(model)["roles"]
        if item.get("role_code")
    ]
    role_reports: List[Dict[str, Any]] = []
    failures: List[Dict[str, Any]] = []
    for path_text in architecture["role_paths"]:
        path = ROOT / path_text
        try:
            report = provision(
                role_path=path,
                username=username,
                user_id=user_id,
                repository_root=repository_root,
                skip_mcp=skip_mcp,
                dry_run=dry_run,
            )
            role_reports.append({"role_config": path_text, **report})
        except Exception as exc:  # noqa: BLE001 - report all remaining failures
            failures.append(
                {
                    "role_config": path_text,
                    "status": "failed",
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                }
            )

    hierarchy_report: Dict[str, Any] = {"status": "skipped_due_to_failures"}
    department_kbs: List[Dict[str, Any]] = []
    knowledge_report: Dict[str, Any] = {"status": "skipped_due_to_failures"}
    retired_agents: List[Dict[str, Any]] = []
    if not failures:
        init_db()
        db = SessionLocal()
        try:
            user = _select_user(db, username=username, user_id=user_id)
            if dry_run:
                department_kbs = [
                    {
                        "code": code,
                        "name": f"{department['name']}知识库",
                        "status": "dry_run",
                    }
                    for code, department in _department_specs(model).items()
                ]
            else:
                department_kbs = _mark_department_kbs(
                    db, user=user, departments=_department_specs(model)
                )
            if retire_unmodeled:
                retired_agents = _retire_unmodeled_agents(
                    db,
                    user=user,
                    expected_roles=set(expected_roles),
                    dry_run=dry_run,
                )
        finally:
            db.close()
        hierarchy_report = apply_company_model(
            model_path=model_path,
            username=username,
            user_id=user_id,
            dry_run=dry_run,
        )
        if seed_knowledge:
            knowledge_report = seed_company_knowledge(
                username=username,
                user_id=user_id,
                knowledge_dir=knowledge_dir,
                dry_run=dry_run,
            )

    provisioned_codes = {
        str(item.get("agent", {}).get("role_code") or "") for item in role_reports
    }
    missing = sorted(set(expected_roles) - provisioned_codes)
    if dry_run:
        status = "dry_run"
    elif failures or missing:
        status = "partial" if role_reports else "failed"
    else:
        status = "ready"
    return {
        "status": status,
        "company": (model.get("company") or {}).get("name"),
        "role_count": len(expected_roles),
        "provisioned": len(role_reports),
        "failed": len(failures),
        "missing_roles": missing,
        "architecture": {
            "role_configs": architecture["role_configs"],
            "knowledge_documents": architecture["knowledge_documents"],
        },
        "department_knowledge_bases": department_kbs,
        "retired_unmodeled_agents": retired_agents,
        "hierarchy": hierarchy_report,
        "knowledge": knowledge_report,
        "roles": role_reports,
        "failures": failures,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="补全知阁数字公司的 38 岗位与七部门知识库")
    parser.add_argument("--username")
    parser.add_argument("--user-id")
    parser.add_argument("--repository-root", default=str(ROOT))
    parser.add_argument("--model", default=str(MODEL_PATH))
    parser.add_argument("--catalog", default=str(CATALOG_PATH))
    parser.add_argument("--knowledge-dir", default=str(KNOWLEDGE_OUTPUT_DIR))
    parser.add_argument(
        "--skip-mcp",
        action="store_true",
        default=True,
        help="默认不启用岗位声明的 MCP；保留给后续按客户系统逐项审批",
    )
    parser.add_argument(
        "--with-mcp",
        action="store_true",
        help="连接并启用岗位声明的 MCP 服务（仅限已批准的只读白名单）",
    )
    parser.add_argument("--skip-knowledge", action="store_true")
    parser.add_argument(
        "--keep-unmodeled-active",
        action="store_true",
        help="保留模型外旧 Agent 的 active 状态；默认退休但保留数据",
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    report = provision_company(
        username=args.username,
        user_id=args.user_id,
        repository_root=Path(args.repository_root).resolve(),
        model_path=Path(args.model).resolve(),
        catalog_path=Path(args.catalog).resolve(),
        knowledge_dir=Path(args.knowledge_dir).resolve(),
        skip_mcp=not args.with_mcp,
        seed_knowledge=not args.skip_knowledge,
        retire_unmodeled=not args.keep_unmodeled_active,
        dry_run=args.dry_run,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] in {"ready", "dry_run"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
