"""Live integration check: DAG -> approval -> HTTP action -> outcome -> learning.

The script uses an isolated SQLite database and a local reference HTTP business
system. It does not claim to replace a customer acceptance test: the adapter URL
and credentials still need to point to the enterprise's real business system.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List


ROOT = Path(__file__).resolve().parent.parent
RUNTIME = Path(tempfile.mkdtemp(prefix="zhige-business-loop-"))
os.environ.update(
    {
        "RAG_DATA_DIR": str(RUNTIME),
        "DB_PATH": str(RUNTIME / "users.db"),
        "LLM_BACKEND": "extractive",
        "EMBEDDING_BACKEND": "onnx",
        "ZHIGE_AUTH_MODE": "local",
        "WEB_SEARCH_ENABLED": "false",
        "RAG_WARMUP": "0",
        "RAG_PRELOAD_LLM": "0",
        "PYTHONUTF8": "1",
    }
)
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

from api.main import app
from src.db.database import SessionLocal, init_db
from src.db.models import (
    AgentRun,
    KnowledgeBase,
    OrganizationLearning,
    SavedAgent,
)
from src.decision_auto import DecisionDraft
from src.middleware.identity import get_local_user
from src.workflow_engine import process_due_tasks


class BusinessSystem(BaseHTTPRequestHandler):
    requests: List[Dict[str, Any]] = []

    def do_POST(self):  # noqa: N802 - stdlib handler contract
        length = int(self.headers.get("Content-Length", "0") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        self.requests.append(
            {
                "path": self.path,
                "idempotency_key": self.headers.get("Idempotency-Key"),
                "body": body,
            }
        )
        response = json.dumps(
            {
                "ok": True,
                "business_id": "KB-RELEASE-20261214",
                "change_set": "enterprise-kb-release-5pct",
            },
            ensure_ascii=False,
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, _format, *_args):
        return


def _json_response(response, expected: int = 200) -> Dict[str, Any]:
    if response.status_code != expected:
        raise AssertionError(
            f"HTTP {response.status_code}, expected {expected}: {response.text[:4000]}"
        )
    payload = response.json()
    if not isinstance(payload, dict):
        raise AssertionError("API response is not an object")
    return payload


def _seed_team(db) -> tuple[Any, List[SavedAgent]]:
    user = get_local_user(db)
    kb_names = ["产品与发布规范", "技术容量与回滚", "质量与财务门禁"]
    kbs = [
        KnowledgeBase(
            user_id=user.id,
            name=name,
            collection_name=f"business_loop_{index}_{user.id}",
            is_default=index == 0,
        )
        for index, name in enumerate(kb_names)
    ]
    db.add_all(kbs)
    db.flush()
    roles = [
        ("product-manager", "product", "产品经理"),
        ("technical-architect", "engineering", "技术架构师"),
        ("quality-risk-officer", "risk", "质量风险官"),
        ("engineering-manager", "engineering", "工程经理 Agent"),
    ]
    agents = [
        SavedAgent(
            user_id=user.id,
            kb_id=kbs[index % 3].id,
            name=name,
            role_code=role,
            department=department,
            instructions=f"负责{name}职责，引用本岗位证据并保留人工决策边界。",
            scope_json=json.dumps(
                {
                    "decision_types": ["release_review", "business_event"],
                    "source_channels": ["decision_collaboration"],
                    "allowed_action_modes": ["assisted", "manual"],
                },
                ensure_ascii=False,
            ),
            status="active",
            max_steps=5,
        )
        for index, (role, department, name) in enumerate(roles)
    ]
    db.add_all(agents)
    db.commit()
    return user, agents


def main() -> int:
    started_at = datetime.now(timezone.utc)
    business = ThreadingHTTPServer(("127.0.0.1", 0), BusinessSystem)
    thread = threading.Thread(target=business.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{business.server_port}"

    # A reference adapter proves the HTTP write path without storing credentials.
    execution_config_value = {
        "default_adapter": "release_sandbox",
        "adapters": {
            "release_sandbox": {
                "url": f"{base_url}/changes/release",
                "method": "POST",
                "compensation_url": f"{base_url}/changes/release/reverse",
                "timeout": 5,
            }
        },
    }
    import src.decision_execution as decision_execution
    import src.agent_orchestration as orchestration

    decision_execution._config = lambda: execution_config_value

    def deterministic_draft(*, agent=None, question: str = "", **_kwargs) -> DecisionDraft:
        name = agent.name if agent else "数字员工"
        manager = agent is not None and agent.role_code == "engineering-manager"
        recommendation = (
            "经理 Agent 汇总：三方意见一致支持在补齐回滚演练后进入 5% 灰度；"
            "高风险动作必须经过两级审批并记录业务回执。"
            if manager
            else f"{name}职责认领：建议先补齐未验证项。全量发布不具备条件，必须转人工审批，分批灰度。"
        )
        return DecisionDraft(
            evidence=[
                {
                    "source": f"{name}-岗位规范.md",
                    "quote": "高风险发布必须具备容量证据、回滚演练和人工审批。",
                    "score": 0.93,
                }
            ],
            options=[],
            recommendation=recommendation,
            decision_basis="岗位规范要求证据化发布和人工审批。",
            risk_level="high",
            source="live_loop_test",
        )

    orchestration.generate_decision_draft = deterministic_draft
    init_db()
    with SessionLocal() as db:
        user, agents = _seed_team(db)
        employee_ids = [agent.id for agent in agents[:3]]
        manager_id = agents[3].id

    evidence: Dict[str, Any] = {
        "status": "failed",
        "started_at": started_at.isoformat(),
        "runtime_dir": str(RUNTIME),
        "business_adapter": base_url,
        "scope": (
            "隔离数据库 + 真实本地 HTTP 写请求；使用确定性岗位草案替代外部大模型，"
            "仍执行真实 DAG、审批、适配器、回执、结果与组织学习链路。"
        ),
    }
    try:
        with TestClient(app) as client:
            created = _json_response(
                client.post(
                    "/api/v1/collaboration-runs",
                    json={
                        "title": "企业知识库 5% 灰度发布",
                        "question": "是否批准企业知识库进入 5% 灰度？",
                        "event_summary": "内测通过；全量容量压测、回滚演练和权限审计尚未完全闭环。",
                        "decision_type": "release_review",
                        "risk_level": "high",
                        "action_mode": "assisted",
                        "employee_ids": employee_ids,
                        "manager_agent_id": manager_id,
                        "execution_adapter": "release_sandbox",
                        "execution_payload": {
                            "change": "enterprise-kb-release-5pct",
                            "cohort": 0.05,
                            "approval_ticket": "CAB-20261214-01",
                            "rollback_plan": "feature-flag-off",
                        },
                        "execution_idempotency_key": "enterprise-kb-release-20261214",
                        "source_event_id": "live-business-loop-20261214",
                        "auto_start": True,
                    },
                ),
                201,
            )
            run_id = created["id"]
            run = _json_response(client.get(f"/api/v1/collaboration-runs/{run_id}"))
            if run["status"] != "succeeded" or not run.get("case_id"):
                raise AssertionError(f"DAG did not complete: {json.dumps(run, ensure_ascii=False)[:4000]}")
            case_id = run["case_id"]
            case = _json_response(client.get(f"/api/v1/decision-cases/{case_id}"))
            if case["status"] != "pending_review":
                raise AssertionError(f"unexpected case status: {case['status']}")
            proposal = _json_response(
                client.get(f"/api/v1/decision-cases/{case_id}/action-proposal")
            )
            if proposal.get("state") != "awaiting_approval":
                raise AssertionError(f"unexpected action proposal state: {proposal}")

            first_review = _json_response(
                client.post(
                    f"/api/v1/decision-cases/{case_id}/review",
                    json={"action": "approve", "note": "业务负责人批准 5% 灰度"},
                )
            )
            second_review = _json_response(
                client.post(
                    f"/api/v1/decision-cases/{case_id}/review",
                    json={"action": "approve", "note": "风险负责人复核通过"},
                )
            )
            if second_review["status"] != "approved":
                raise AssertionError(f"approval chain incomplete: {second_review['status']}")

            preflight = _json_response(
                client.post(f"/api/v1/decision-cases/{case_id}/preflight")
            )
            if not preflight.get("ok"):
                raise AssertionError(f"preflight failed: {preflight}")

            executed = _json_response(
                client.post(
                    f"/api/v1/decision-cases/{case_id}/execute",
                    json={"async_execute": False},
                )
            )
            if executed.get("execution_status") != "succeeded":
                raise AssertionError(f"business execution failed: {executed}")

            outcome = _json_response(
                client.post(
                    f"/api/v1/decision-cases/{case_id}/outcome",
                    json={
                        "outcome_status": "succeeded",
                        "summary": "5% 灰度变更创建成功，错误率与 P95 延迟在护栏内。",
                        "metrics": {"error_rate": 0.002, "p95_ms": 380, "rework_count": 0},
                    },
                )
            )
            process_due_tasks(limit=20)
            learning = _json_response(
                client.get(f"/api/v1/organization-learning?case_id={case_id}&limit=100")
            )

        with SessionLocal() as db:
            agent_runs = db.query(AgentRun).filter(AgentRun.case_id == case_id).all()
            learning_rows = db.query(OrganizationLearning).filter_by(case_id=case_id).all()
        if len(agent_runs) != 4 or any(row.status != "succeeded" for row in agent_runs):
            raise AssertionError("expected four successful AgentRuns")
        if not learning_rows:
            raise AssertionError("organization learning artefacts were not persisted")
        if not any(item["path"] == "/changes/release" for item in BusinessSystem.requests):
            raise AssertionError("business system did not receive the write request")

        evidence.update(
            {
                "status": "succeeded",
                "run_id": run_id,
                "case_id": case_id,
                "dag": {
                    "status": run["status"],
                    "progress": run["progress"],
                    "tasks": [
                        {
                            "agent_id": task["agent_id"],
                            "kind": task["kind"],
                            "dependencies": task["dependencies"],
                            "status": task["status"],
                            "agent_run_id": task["agent_run_id"],
                            "evidence_count": len(task["evidence"]),
                        }
                        for task in run["tasks"]
                    ],
                },
                "approval": {
                    "first_status": first_review["status"],
                    "final_status": second_review["status"],
                },
                "action_proposal": {
                    "state": proposal["state"],
                    "action": proposal["action"],
                    "idempotency_key": proposal["idempotency_key"],
                    "rollback_plan": proposal["rollback_plan"],
                    "compensation_configured": proposal["compensation_configured"],
                    "parameter_keys": sorted(proposal["parameters"]),
                },
                "preflight": preflight,
                "execution": {
                    "status": executed["execution_status"],
                    "adapter": executed["execution_adapter"],
                    "attempts": executed["execution_attempts"],
                    "receipt": executed["execution_receipt"],
                },
                "outcome": {
                    "status": outcome["outcome_status"],
                    "summary": outcome["outcome_summary"],
                    "metrics": outcome["outcome_metrics"],
                },
                "business_http_requests": BusinessSystem.requests,
                "agent_runs": len(agent_runs),
                "learning_kinds": sorted({row.kind for row in learning_rows}),
                "learning_api_total": learning["total"],
                "finished_at": datetime.now(timezone.utc).isoformat(),
                "duration_ms": round(
                    (datetime.now(timezone.utc) - started_at).total_seconds() * 1000,
                    2,
                ),
            }
        )
        output = ROOT / "data" / "eval" / "business_loop_live_20261214.json"
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(evidence, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:  # noqa: BLE001 - failure must still leave evidence
        evidence.update(
            {
                "status": "failed",
                "error": f"{type(exc).__name__}: {exc}",
                "business_http_requests": BusinessSystem.requests,
                "finished_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        output = ROOT / "data" / "eval" / "business_loop_live_20261214.json"
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(evidence, ensure_ascii=False, indent=2))
        return 1
    finally:
        business.shutdown()
        business.server_close()
        thread.join(timeout=2)


if __name__ == "__main__":
    raise SystemExit(main())
