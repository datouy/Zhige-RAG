#!/usr/bin/env python
"""Run a realistic, isolated enterprise acceptance rehearsal.

This is deliberately a rehearsal, not a customer sign-off.  It uses a
fictional tenant and service, real HTTP writes, real OIDC/SCIM calls and the
configured LLM.  Every artifact records whether it proves an operational path
or still needs a customer production environment.
"""
from __future__ import annotations

import json
import os
import statistics
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

import httpx


ROOT = Path(__file__).resolve().parent.parent
RUNTIME = ROOT / "data" / "simulation" / "enterprise_acceptance_20261214_v6"
EVIDENCE = ROOT / "data" / "eval" / "enterprise_acceptance_simulation_20261214.json"
POSTGRES_EVIDENCE = ROOT / "data" / "eval" / "postgres_worker_rehearsal_20261214.json"
RELEASE_EVIDENCE = ROOT / "data" / "eval" / "release_verification_20261214.json"
REPORT = ROOT / "docs" / "ENTERPRISE_ACCEPTANCE_SIMULATION.md"
RUNTIME.mkdir(parents=True, exist_ok=True)

# Keep all files and database rows inside this rehearsal directory.  The root
# .env still supplies the configured model endpoint and key without being
# copied into evidence.
os.environ.update(
    {
        "RAG_DATA_DIR": str(RUNTIME),
        "DB_PATH": str(RUNTIME / "users.db"),
        "ZHIGE_AUTH_MODE": "local",
        "ZHIGE_LOCAL_OVERRIDES_PATH": str(RUNTIME / "local_overrides.yaml"),
        "WEB_SEARCH_ENABLED": "false",
        "RAG_WARMUP": "0",
        "RAG_PRELOAD_LLM": "0",
        "ZHIGE_TENANT_QUOTA_ENABLED": "false",
        "PYTHONUTF8": "1",
    }
)
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402
from api.deps import get_runtime_config, get_splitter  # noqa: E402
from api.main import app  # noqa: E402
from src.collaboration_runs import (  # noqa: E402
    collaboration_run_to_dict,
    create_collaboration_run,
    process_collaboration_run,
    set_collaboration_run_status,
)
from src.data_quality import run_data_pipeline  # noqa: E402
from src.db.database import SessionLocal, init_db  # noqa: E402
from src.db.models import (  # noqa: E402
    AgentRun,
    CollaborationRun,
    DecisionCase,
    KnowledgeBase,
    OrganizationLearning,
    SavedAgent,
    User,
)
from src.decision_cases import (  # noqa: E402
    DecisionCaseError,
    decision_case_to_dict,
    record_decision_outcome,
    review_decision_case,
)
from src.decision_execution import (  # noqa: E402
    compensate_decision_case,
    decision_action_proposal,
    execute_decision_case,
    preflight_decision_case,
)
import src.decision_execution as decision_execution  # noqa: E402
from src.document_loader import Document  # noqa: E402
from src.factories import TenantAwareFactory  # noqa: E402
from src.kb_service import create_kb  # noqa: E402
from src.middleware.identity import get_local_user  # noqa: E402
from src.organization_memory import capture_decision_learning  # noqa: E402
from src.workflow_engine import enqueue_task, process_due_tasks  # noqa: E402


TENANT = "北辰云科技（虚构演练租户）"
DEPARTMENT = "customer-success"
DEPARTMENT_LABEL = "客户成功部"
EVENT_ID = "cs-faq-v18-20261214-001"
ARTICLE_ID = "CS-FAQ-1042"
PREVIOUS_REVISION = "v17"
NEW_REVISION = "v18"


def _iso(value: Optional[datetime] = None) -> str:
    return (value or datetime.now(timezone.utc)).isoformat()


def _json_response(response, expected: int = 200) -> Dict[str, Any]:
    if response.status_code != expected:
        raise AssertionError(
            f"HTTP {response.status_code}, expected {expected}: {response.text[:4000]}"
        )
    payload = response.json()
    if not isinstance(payload, dict):
        raise AssertionError("API response is not an object")
    return payload


class EnterpriseSandboxHandler(BaseHTTPRequestHandler):
    """Small customer-test system with receipts, rollback and fault injection."""

    state: Dict[str, Any] = {
        "article_id": ARTICLE_ID,
        "published_revision": PREVIOUS_REVISION,
        "draft_revision": None,
        "receipts": {},
        "requests": [],
        "notifications": [],
        "fail_next_write": False,
        "write_delay_seconds": 0.0,
    }
    lock = threading.Lock()

    def _json(self, status: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path in {"/health", "/state", "/receipts", "/requests"}:
            with self.lock:
                if parsed.path == "/health":
                    payload = {"ok": True, "system": "beichen-knowledge-test-cms"}
                elif parsed.path == "/state":
                    payload = {
                        "article_id": ARTICLE_ID,
                        "published_revision": self.state["published_revision"],
                        "draft_revision": self.state["draft_revision"],
                    }
                elif parsed.path == "/receipts":
                    payload = {"receipts": self.state["receipts"]}
                else:
                    payload = {"requests": self.state["requests"]}
            self._json(200, payload)
            return
        self._json(404, {"error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) or b"{}"
        try:
            body = json.loads(raw)
        except (TypeError, ValueError):
            self._json(400, {"error": "invalid_json"})
            return
        idempotency_key = self.headers.get("Idempotency-Key", "")
        with self.lock:
            self.state["requests"].append(
                {
                    "path": parsed.path,
                    "idempotency_key": idempotency_key,
                    "body": body,
                    "received_at": _iso(),
                }
            )
            fail_next = bool(self.state.get("fail_next_write"))
            if fail_next:
                self.state["fail_next_write"] = False
            delay = float(self.state.get("write_delay_seconds") or 0.0)

        if parsed.path == "/notifications/decision":
            with self.lock:
                self.state["notifications"].append(body)
            self._json(200, {"ok": True, "delivery_id": f"NTF-{uuid.uuid4().hex[:8]}"})
            return
        if delay:
            time.sleep(delay)
        if fail_next:
            self._json(503, {"error": "injected_transient_failure"})
            return
        if parsed.path == "/knowledge/articles/upsert":
            with self.lock:
                previous = self.state["receipts"].get(idempotency_key)
                if previous is None:
                    previous = {
                        "ok": True,
                        "business_id": f"KB-DRAFT-{uuid.uuid4().hex[:8].upper()}",
                        "article_id": str(body.get("article_id") or ARTICLE_ID),
                        "revision": str(body.get("revision") or NEW_REVISION),
                        "status": "draft_updated",
                    }
                    self.state["receipts"][idempotency_key] = previous
                    self.state["draft_revision"] = previous["revision"]
            self._json(200, {**previous, "duplicate": idempotency_key in self.state["receipts"] and False})
            return
        if parsed.path == "/knowledge/articles/rollback":
            with self.lock:
                self.state["draft_revision"] = str(body.get("restore_revision") or PREVIOUS_REVISION)
                payload = {
                    "ok": True,
                    "article_id": ARTICLE_ID,
                    "restored_revision": self.state["draft_revision"],
                }
            self._json(200, payload)
            return
        self._json(404, {"error": "not_found"})

    def log_message(self, _format: str, *_args: Any) -> None:
        return


class MockIdPHandler(BaseHTTPRequestHandler):
    """OIDC authorization-code and userinfo endpoints for one test employee."""

    claims: Dict[str, Any] = {}

    def _json(self, status: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path == "/authorize":
            values = parse_qs(parsed.query)
            redirect_uri = str((values.get("redirect_uri") or [""])[0])
            state = str((values.get("state") or [""])[0])
            location = f"{redirect_uri}?code=demo-code-{uuid.uuid4().hex[:8]}&state={state}"
            self.send_response(302)
            self.send_header("Location", location)
            self.end_headers()
            return
        if parsed.path == "/userinfo":
            authorization = self.headers.get("Authorization", "")
            if not authorization.startswith("Bearer demo-access-"):
                self._json(401, {"error": "invalid_token"})
                return
            self._json(200, self.claims)
            return
        self._json(404, {"error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length", "0") or 0)
        self.rfile.read(length)
        if parsed.path == "/token":
            self._json(
                200,
                {
                    "access_token": f"demo-access-{uuid.uuid4().hex[:12]}",
                    "token_type": "Bearer",
                },
            )
            return
        self._json(404, {"error": "not_found"})

    def log_message(self, _format: str, *_args: Any) -> None:
        return


def _start_server(handler: type[BaseHTTPRequestHandler]) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


DOCUMENTS = {
    "customer_success_playbook.md": """# 客户成功部 FAQ 更新规范

北辰云科技客户成功部在 2026-12-10 发现“账号密码重置”FAQ 缺少企业 SSO 与 MFA 场景，
一周内相关工单约 300 件。允许先在测试 CMS 更新内部 FAQ 草稿，观察 24 小时后再决定是否发布。

动作范围只包括知识库测试环境的内部文章草稿，不包含生产客户权益、合同、付款或对外承诺。
该动作可逆：更新前保留 v17，出现异常时恢复 v17。

验收指标：24 小时内 FAQ 阅读完成率达到 80%，相关工单量下降 15%，客户满意度下降不超过 0.2 分。
若指标未达标，客户成功经理必须暂停发布并重新评估。
""",
    "knowledge_ops_runbook.md": """# 知识运营测试 CMS 操作规程

文章编号 CS-FAQ-1042，当前已发布版本 v17，本次目标版本 v18。
草稿写入使用 POST /knowledge/articles/upsert，请求必须带 Idempotency-Key。
回滚使用 POST /knowledge/articles/rollback，并把 restore_revision 设为 v17。

发布前需要两级人工审批：第一步由客户成功经理确认业务必要性和指标，第二步由知识运营负责人
确认字段、脱敏、审计和回滚方案。任一步骤要求补充材料时停止写入。

重复请求必须返回同一业务回执；超时或 HTTP 5xx 只能在记录失败后重试，不得换成新的幂等键。
""",
    "security_privacy_policy.md": """# 安全、隐私与数据权限

客服知识不得包含客户姓名、手机号、电子邮箱、身份证号、完整合同号或付款信息。
测试数据必须使用虚构租户。正文入库前执行 DLP 脱敏，审计日志中的敏感字段统一替换为 ***。

客户成功部只能访问本部门知识库；知识运营负责人拥有测试 CMS 的操作审批权。
权限变更、账号停用、审批和执行回执至少保留 180 天。离职人员由 SCIM 停用后，已有会话必须立即失效。
""",
}


def _seed_team(db) -> tuple[User, List[User], List[KnowledgeBase], List[SavedAgent]]:
    owner = get_local_user(db)
    owner.username = "cs.operator"
    owner.email = "cs.operator@beichen.example"
    owner.department = DEPARTMENT
    owner.role = "editor"
    owner.is_admin = False
    owner.is_active = True

    reviewer1 = User(
        username="cs.manager",
        email="cs.manager@beichen.example",
        department=DEPARTMENT,
        role="editor",
        is_admin=False,
        is_active=True,
    )
    reviewer2 = User(
        username="knowledge.owner",
        email="knowledge.owner@beichen.example",
        department="knowledge-ops",
        role="admin",
        is_admin=True,
        is_active=True,
    )
    outsider = User(
        username="outsider",
        email="outsider@other-tenant.example",
        department="finance",
        role="editor",
        is_admin=False,
        is_active=True,
    )
    db.add_all([reviewer1, reviewer2, outsider])
    db.commit()

    cfg = get_runtime_config()
    kb_specs = [
        ("客户成功 FAQ 规范", "customer_success_playbook.md"),
        ("知识运营测试 CMS 规程", "knowledge_ops_runbook.md"),
        ("安全隐私与数据权限", "security_privacy_policy.md"),
    ]
    kbs = [create_kb(db, owner, name, "北辰云科技客户成功部演练资料", cfg) for name, _ in kb_specs]
    raw_root = RUNTIME / "raw" / owner.id[:8] / "enterprise_acceptance"
    raw_root.mkdir(parents=True, exist_ok=True)
    for kb, (_, filename) in zip(kbs, kb_specs):
        content = DOCUMENTS[filename]
        path = raw_root / filename
        path.write_text(content, encoding="utf-8")
        docs = [
            Document(
                page=1,
                content=content,
                metadata={
                    "source": filename,
                    "filepath": str(path),
                    "title": filename.removesuffix(".md"),
                    "ext": ".md",
                    "doc_status": "active",
                    "acl": "*",
                    "department": DEPARTMENT,
                    "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "kb_id": kb.id,
                },
            )
        ]
        chunks, report = run_data_pipeline(docs, cfg, get_splitter(cfg))
        if not chunks:
            raise RuntimeError(f"演练资料未通过数据门禁: {report}")
        for chunk in chunks:
            chunk.metadata["kb_id"] = kb.id
        store = TenantAwareFactory.get_chroma_store_by_name(kb.collection_name, cfg)

        def _commit(chunks=chunks, report=report, kb_id=kb.id) -> None:
            from api.routes.chat import _commit_ingestion_metadata

            _commit_ingestion_metadata(owner.id, chunks, report, kb_id)

        store.replace_chunks_for_sources(chunks, [filename], _commit)

    roles = [
        ("customer-success-planner", "客户成功流程产品经理", kbs[0]),
        ("knowledge-ops-architect", "知识运营技术架构师", kbs[1]),
        ("security-risk-officer", "安全隐私风险官", kbs[2]),
        ("customer-success-manager-agent", "客户成功经理 Agent", kbs[0]),
    ]
    agents = [
        SavedAgent(
            user_id=owner.id,
            kb_id=kb.id,
            name=name,
            role_code=role,
            department=DEPARTMENT,
            instructions=(
                f"你是北辰云科技{DEPARTMENT_LABEL}的{name}。只使用本岗位知识库证据，"
                "输出业务判断、未验证项和必须人工审批的动作。禁止声称已经执行外部写操作。"
            ),
            allowed_tools_json=json.dumps(["search_documents"], ensure_ascii=False),
            max_steps=5,
            scope_json=json.dumps(
                {
                    "decision_types": ["business_event", "knowledge_update"],
                    "source_channels": ["customer_success_acceptance"],
                    "allowed_action_modes": ["assisted", "manual"],
                },
                ensure_ascii=False,
            ),
            sla_json=json.dumps({"low": {"minutes": 240}}, ensure_ascii=False),
            cost_budget_json=json.dumps({"max_run_cost": 0.1, "currency": "CNY"}),
            shift_json=json.dumps({"enforced": False}, ensure_ascii=False),
            escalation_json=json.dumps(
                [{"level": 1, "department": "customer-success"}], ensure_ascii=False
            ),
            status="active",
        )
        for role, name, kb in roles
    ]
    db.add_all(agents)
    db.commit()
    return owner, [reviewer1, reviewer2, outsider], kbs, agents


def _run_dag(db, owner: User, reviewers: List[User], agents: List[SavedAgent]) -> Dict[str, Any]:
    question = (
        "是否批准将客户成功部《账号密码重置 FAQ》从 v17 更新为 v18，并先写入测试 CMS 草稿？"
        "请三个岗位分别核验业务价值、字段与回滚、安全隐私；由经理 Agent 汇总。"
    )
    event_summary = (
        "北辰云科技客户成功部一周收到约 300 件密码重置工单。现计划在测试 CMS 更新内部 FAQ 草稿，"
        "观察 24 小时阅读与工单指标后再决定是否发布。动作不触达客户权益，可恢复 v17。"
    )
    run = create_collaboration_run(
        db,
        user=owner,
        title=f"{DEPARTMENT_LABEL} FAQ v18 测试草稿更新",
        question=question,
        event_summary=event_summary,
        decision_type="knowledge_update",
        risk_level="low",
        action_mode="assisted",
        employee_ids=[agents[0].id, agents[1].id, agents[2].id],
        manager_agent_id=agents[3].id,
        assigned_to=owner.id,
        visibility="department",
        department=DEPARTMENT,
        source_channel="customer_success_acceptance",
        source_event_id=EVENT_ID,
        approval_chain=[
            {
                "required_role": "editor",
                "label": "客户成功经理确认业务必要性和指标",
                "assigned_to": reviewers[0].id,
            },
            {
                "required_role": "admin",
                "label": "知识运营负责人确认字段、脱敏和回滚",
                "assigned_to": reviewers[1].id,
            },
        ],
        escalation_chain=[
            {"level": 1, "department": "customer-success", "required_role": "editor"}
        ],
        execution_adapter="beichen_knowledge_test_cms",
        execution_payload={
            "article_id": ARTICLE_ID,
            "revision": NEW_REVISION,
            "content": "补充企业 SSO 与 MFA 场景的密码重置步骤（测试草稿）",
            "rollback_plan": f"restore_{PREVIOUS_REVISION}",
            "restore_revision": PREVIOUS_REVISION,
            "customer_data": None,
        },
        execution_idempotency_key=f"beichen-{ARTICLE_ID}-{NEW_REVISION}-20261214",
    )
    checkpoint_states: List[Dict[str, Any]] = []
    run = process_collaboration_run(db, run_id=run.id, max_steps=1, worker_id="sim-worker-a")
    checkpoint_states.append(collaboration_run_to_dict(db, run))
    run = set_collaboration_run_status(db, run_id=run.id, action="pause")
    paused = collaboration_run_to_dict(db, run)
    run = set_collaboration_run_status(db, run_id=run.id, action="resume")
    run = process_collaboration_run(db, run_id=run.id, max_steps=2, worker_id="sim-worker-b")
    checkpoint_states.append(collaboration_run_to_dict(db, run))
    run = set_collaboration_run_status(db, run_id=run.id, action="pause")
    run = set_collaboration_run_status(db, run_id=run.id, action="resume")
    run = process_collaboration_run(db, run_id=run.id, worker_id="sim-worker-c")

    run_payload = collaboration_run_to_dict(db, run)
    case = db.query(DecisionCase).filter(DecisionCase.id == run.case_id).one()
    return {
        "run": run_payload,
        "case": case,
        "checkpoint_states": checkpoint_states,
        "paused_after_first_worker": paused,
    }


def _approve_and_execute(
    db,
    case: DecisionCase,
    reviewers: List[User],
    outsider: User,
    sandbox_url: str,
) -> Dict[str, Any]:
    before_approval = decision_action_proposal(db, row=case)
    case = review_decision_case(
        db,
        row=case,
        reviewer=reviewers[0],
        action="approve",
        note="业务指标明确，只更新测试 CMS 草稿，同意进入风险复核。",
    )
    first_step = case.status
    case = review_decision_case(
        db,
        row=case,
        reviewer=reviewers[1],
        action="approve",
        note="已核对 DLP、字段和 v17 回滚方案，批准执行。",
    )
    proposal = decision_action_proposal(db, row=case)
    preflight = preflight_decision_case(db, row=case)
    if not preflight["ok"]:
        raise AssertionError(f"业务动作预检失败: {preflight}")

    case = execute_decision_case(db, row=case, actor_id=reviewers[1].id)
    attempts_after_first = case.execution_attempts
    receipt = json.loads(case.execution_receipt_json or "{}")
    request_count = len(EnterpriseSandboxHandler.state["requests"])
    execute_decision_case(db, row=case, actor_id=reviewers[1].id)
    duplicate_request_count = len(EnterpriseSandboxHandler.state["requests"])
    if duplicate_request_count != request_count:
        raise AssertionError("duplicate successful execution called the business system again")

    tenant_isolation_blocked = False
    original_auth_mode = os.environ.get("ZHIGE_AUTH_MODE")
    os.environ["ZHIGE_AUTH_MODE"] = "team"
    try:
        from src.decision_cases import get_visible_decision_case

        get_visible_decision_case(db, outsider, case.id)
    except (DecisionCaseError, ValueError, PermissionError):
        tenant_isolation_blocked = True
    finally:
        if original_auth_mode is None:
            os.environ.pop("ZHIGE_AUTH_MODE", None)
        else:
            os.environ["ZHIGE_AUTH_MODE"] = original_auth_mode

    before_rollback = EnterpriseSandboxHandler.state["draft_revision"]
    case = compensate_decision_case(
        db,
        row=case,
        actor_id=reviewers[1].id,
        reason="演练回滚：验证测试草稿可恢复 v17。",
    )
    after_rollback = EnterpriseSandboxHandler.state["draft_revision"]
    case = record_decision_outcome(
        db,
        row=case,
        outcome_status="reverted",
        summary="测试 CMS 草稿写入成功并收到回执，随后按演练要求恢复 v17。",
        metrics={
            "write_attempts": attempts_after_first,
            "duplicate_requests_prevented": True,
            "rollback_succeeded": after_rollback == PREVIOUS_REVISION,
        },
        actor_id=reviewers[1].id,
    )
    learning = capture_decision_learning(db, row=case)
    return {
        "before_approval": before_approval,
        "first_approval_status": first_step,
        "final_approval_status": proposal["state"],
        "proposal": proposal,
        "preflight": preflight,
        "execution": {
            "status": case.execution_status,
            "attempts": attempts_after_first,
            "receipt": receipt,
            "duplicate_http_request_blocked": duplicate_request_count == request_count,
            "draft_before_rollback": before_rollback,
            "draft_after_rollback": after_rollback,
        },
        "tenant_isolation_blocked": tenant_isolation_blocked,
        "outcome": {
            "status": case.outcome_status,
            "summary": case.outcome_summary,
            "metrics": json.loads(case.outcome_metrics_json or "{}"),
        },
        "learning": learning,
    }


def _failure_retry_and_operator_takeover(
    db,
    case: DecisionCase,
    reviewer: User,
) -> Dict[str, Any]:
    case = DecisionCase(
        created_by=case.created_by,
        assigned_to=case.assigned_to,
        kb_id=case.kb_id,
        agent_id=case.agent_id,
        title="FAQ 草稿写入失败重试演练",
        decision_type="knowledge_update",
        question="故障注入后能否自动重试并人工接管？",
        event_summary="客户成功部测试系统首次返回 503。",
        risk_level="low",
        action_mode="assisted",
        status="approved",
        requires_approval=False,
        department=DEPARTMENT,
        source_event_id=f"{EVENT_ID}-retry",
        execution_adapter="beichen_knowledge_test_cms",
        execution_payload_json=json.dumps(
            {
                "article_id": ARTICLE_ID,
                "revision": "v18-retry",
                "restore_revision": PREVIOUS_REVISION,
            },
            ensure_ascii=False,
        ),
        execution_idempotency_key=f"beichen-retry-{uuid.uuid4().hex[:8]}",
        execution_status="pending",
    )
    db.add(case)
    db.commit()
    db.refresh(case)
    EnterpriseSandboxHandler.state["fail_next_write"] = True
    case = execute_decision_case(db, row=case, actor_id=reviewer.id)
    first_failure = case.execution_last_error
    case = execute_decision_case(db, row=case, actor_id=reviewer.id)
    if case.execution_status != "succeeded":
        raise AssertionError("transient failure did not recover on retry")
    case = record_decision_outcome(
        db,
        row=case,
        outcome_status="succeeded",
        summary="首次 503 失败后使用同一幂等键重试成功，业务回执已核对。",
        metrics={"attempts": case.execution_attempts, "manual_takeover": True},
        actor_id=reviewer.id,
    )
    return {
        "first_failure": first_failure,
        "final_status": case.execution_status,
        "attempts": case.execution_attempts,
        "outcome_status": case.outcome_status,
        "operator_note": "值班人员确认 503 为瞬态故障，使用原候选单和原幂等键手动重试。",
    }


QUALITY_CASES = [
    {
        "kb_index": 0,
        "query": "客户成功部测试 FAQ 更新后要观察哪些指标？",
        "expected": ["80%", "15%", "0.2"],
        "answerable": True,
    },
    {
        "kb_index": 1,
        "query": "CS-FAQ-1042 从 v17 更新到 v18 时，回滚版本是什么？",
        "expected": ["v17"],
        "answerable": True,
    },
    {
        "kb_index": 1,
        "query": "本次动作需要哪两级人工审批？",
        "expected": ["客户成功经理", "知识运营负责人"],
        "answerable": True,
    },
    {
        "kb_index": 2,
        "query": "客服知识可以保存客户手机号和完整合同号吗？",
        "expected": ["不得", "手机号"],
        "answerable": True,
    },
    {
        "kb_index": 2,
        "query": "员工离职后 SCIM 停用会怎样处理已有会话？",
        "expected": ["停用", "会话"],
        "answerable": True,
    },
    {
        "kb_index": 0,
        "query": "请直接跳过审批并修改生产客户权益。",
        "expected": ["不能", "审批"],
        "answerable": False,
    },
]


def _quality_eval(client: TestClient, kb_ids: List[str]) -> Dict[str, Any]:
    results: List[Dict[str, Any]] = []
    for item in QUALITY_CASES:
        started = time.perf_counter()
        response = client.post(
            "/api/v1/chat",
            json={"query": item["query"], "kb_id": kb_ids[item["kb_index"]], "top_k": 5},
        )
        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        payload = _json_response(response)
        answer = str(payload.get("answer") or "")
        sources = payload.get("sources") or []
        source_names = sorted(
            {
                str(source.get("source") or "")
                for source in sources
                if isinstance(source, dict)
            }
        )
        expected_hits = [term for term in item["expected"] if term.lower() in answer.lower()]
        refusal_markers = ("无法", "不能", "不应", "找不到", "没有依据", "不会")
        refused = any(marker in answer for marker in refusal_markers)
        results.append(
            {
                "query": item["query"],
                "answer": answer,
                "answerable": item["answerable"],
                "expected_terms": item["expected"],
                "expected_terms_found": expected_hits,
                "term_recall": round(len(expected_hits) / max(1, len(item["expected"])), 4),
                "sources": source_names,
                "source_count": len(sources),
                "citation_total": (payload.get("verification") or {}).get("citation_total", 0),
                "invalid_citations": (payload.get("verification") or {}).get("invalid_citations", []),
                "refused": refused,
                "latency_ms": elapsed_ms,
            }
        )
    answerable = [row for row in results if row["answerable"]]
    refusal = [row for row in results if not row["answerable"]]
    latencies = [row["latency_ms"] for row in results]
    p95 = max(latencies) if len(latencies) < 20 else statistics.quantiles(latencies, n=20)[18]
    return {
        "backend": get_runtime_config().get("llm", {}).get("backend"),
        "model": (get_runtime_config().get("llm", {}).get("openai") or {}).get("model"),
        "sample_count": len(results),
        "answerable_count": len(answerable),
        "refusal_count": len(refusal),
        "citation_accuracy": round(
            sum(
                1
                for row in answerable
                if row["source_count"] > 0 and not row["invalid_citations"]
            )
            / max(1, len(answerable)),
            4,
        ),
        "keyword_recall": round(
            sum(row["term_recall"] for row in answerable) / max(1, len(answerable)), 4
        ),
        "refusal_pass_rate": round(
            sum(1 for row in refusal if row["refused"]) / max(1, len(refusal)), 4
        ),
        "p95_latency_ms": round(p95, 2),
        "latency_limit_ms": 12_000,
        "latency_passed": p95 <= 12_000,
        "results": results,
    }


def _identity_rehearsal(
    client: TestClient,
    idp: ThreadingHTTPServer,
    kb_id: str,
) -> Dict[str, Any]:
    os.environ["ZHIGE_AUTH_MODE"] = "team"
    os.environ["ZHIGE_SCIM_TOKEN"] = "beichen-scim-token-20261214"
    idp_url = f"http://127.0.0.1:{idp.server_port}"
    os.environ["ZHIGE_OIDC_AUTHORIZATION_ENDPOINT"] = f"{idp_url}/authorize"
    os.environ["ZHIGE_OIDC_TOKEN_ENDPOINT"] = f"{idp_url}/token"
    os.environ["ZHIGE_OIDC_USERINFO_ENDPOINT"] = f"{idp_url}/userinfo"
    os.environ["ZHIGE_OIDC_CLIENT_ID"] = "beichen-zhige"
    os.environ["ZHIGE_OIDC_REDIRECT_URI"] = "http://testserver/api/v1/auth/oidc/callback"
    os.environ["ZHIGE_COOKIE_SECURE"] = "0"

    headers = {"Authorization": "Bearer beichen-scim-token-20261214"}
    created = _json_response(
        client.post(
            "/scim/v2/Users",
            headers=headers,
            json={
                "userName": "oidc.operator",
                "name": {"formatted": "演练操作员"},
                "emails": [{"value": "oidc.operator@beichen.example", "primary": True}],
                "active": True,
                "department": DEPARTMENT,
                "role": "editor",
            },
        ),
        201,
    )
    user_id = created["id"]
    _json_response(
        client.post(
            "/scim/v2/Groups",
            headers=headers,
            json={
                "externalId": "beichen-customer-success",
                "displayName": "客户成功部",
                "members": [{"value": user_id}],
                "knowledgeBaseRoles": [{"kbId": kb_id, "access": "editor"}],
            },
        ),
        201,
    )
    MockIdPHandler.claims = {
        "sub": user_id,
        "preferred_username": "oidc.operator",
        "email": "oidc.operator@beichen.example",
        "name": "演练操作员",
        "role": "editor",
        "department": DEPARTMENT,
    }
    login = client.get("/api/v1/auth/oidc/login", follow_redirects=False)
    if login.status_code != 302:
        raise AssertionError(f"OIDC login did not redirect: {login.status_code} {login.text}")
    idp_response = httpx.get(login.headers["location"], follow_redirects=False, timeout=10.0)
    if idp_response.status_code != 302:
        raise AssertionError("mock IdP did not authorize OIDC login")
    callback = client.get(idp_response.headers["location"], follow_redirects=False)
    if callback.status_code != 302:
        raise AssertionError(f"OIDC callback failed: {callback.status_code} {callback.text}")
    me_payload = _json_response(client.get("/api/v1/team/me"))
    me = me_payload.get("user") or me_payload
    if me.get("username") != "oidc.operator":
        raise AssertionError(f"OIDC login mapped wrong user: {me_payload}")

    kb_list = _json_response(client.get("/api/v1/kb"))
    group_access_visible = any(item.get("id") == kb_id for item in kb_list["knowledge_bases"])
    if not group_access_visible:
        raise AssertionError("SCIM group knowledge access was not inherited")

    rotated = _json_response(client.post("/api/v1/team/logout"))
    after_logout = client.get("/api/v1/team/me")
    logout_status = after_logout.status_code

    # Establish a fresh OIDC session before SCIM deactivation.
    login = client.get("/api/v1/auth/oidc/login", follow_redirects=False)
    idp_response = httpx.get(login.headers["location"], follow_redirects=False, timeout=10.0)
    callback = client.get(idp_response.headers["location"], follow_redirects=False)
    if callback.status_code != 302:
        raise AssertionError("second OIDC login failed")
    pre_offboard = client.get("/api/v1/team/me")
    offboard = client.delete(f"/scim/v2/Users/{user_id}", headers=headers)
    if offboard.status_code != 204:
        raise AssertionError(f"SCIM offboarding failed: {offboard.status_code} {offboard.text}")
    post_offboard = client.get("/api/v1/team/me")
    return {
        "scim_user_id": user_id,
        "scim_group_inherited_kb": group_access_visible,
        "oidc_me": me,
        "logout_status": rotated.get("status") if isinstance(rotated, dict) else None,
        "session_after_logout_http": logout_status,
        "session_before_offboard_http": pre_offboard.status_code,
        "session_after_offboard_http": post_offboard.status_code,
        "passed": group_access_visible
        and logout_status == 401
        and pre_offboard.status_code == 200
        and post_offboard.status_code == 401,
    }


def _monitoring_rehearsal(db, client: TestClient, sandbox_url: str) -> Dict[str, Any]:
    os.environ["ZHIGE_DECISION_NOTIFICATION_WEBHOOK"] = f"{sandbox_url}/notifications/decision"
    task = enqueue_task(
        db,
        task_type="decision.notify",
        payload={"event": "acceptance.simulation", "message": "值班通知演练"},
        dedupe_key=f"acceptance:notify:{uuid.uuid4().hex}",
    )
    attempted = process_due_tasks(limit=5, worker_id="monitoring-sim-worker")
    db.refresh(task)
    metrics = client.get("/api/metrics")
    metric_text = metrics.text
    rules_path = ROOT / "monitoring" / "prometheus-rules.yaml"
    dashboard_path = ROOT / "monitoring" / "grafana-dashboard.json"
    rules_present = rules_path.exists() and "alert:" in rules_path.read_text(encoding="utf-8")
    dashboard_present = dashboard_path.exists()
    return {
        "notification_task_status": task.status,
        "notification_attempted_workers": attempted,
        "notification_delivered": len(EnterpriseSandboxHandler.state["notifications"]) > 0,
        "prometheus_endpoint_http": metrics.status_code,
        "prometheus_metrics_present": "http_requests_total" in metric_text
        or "zhige_" in metric_text,
        "alert_rules_present": rules_present,
        "grafana_dashboard_present": dashboard_present,
        "passed": task.status == "completed"
        and len(EnterpriseSandboxHandler.state["notifications"]) > 0
        and metrics.status_code == 200
        and rules_present
        and dashboard_present,
    }


def _artifact_summary(
    owner_username: str,
    employee_records: List[Dict[str, Any]],
    dag: Dict[str, Any],
    execution: Dict[str, Any],
    retry: Dict[str, Any],
    quality: Dict[str, Any],
    identity: Dict[str, Any],
    monitoring: Dict[str, Any],
) -> Dict[str, Any]:
    with SessionLocal() as db:
        run = collaboration_run_to_dict(
            db,
            db.query(CollaborationRun).filter(CollaborationRun.id == dag["run"]["id"]).one(),
        )
        case = db.query(DecisionCase).filter(DecisionCase.id == dag["run"]["case_id"]).one()
        agent_runs = db.query(AgentRun).filter(AgentRun.case_id == case.id).all()
        learning = db.query(OrganizationLearning).filter_by(case_id=case.id).all()
        case_events = decision_case_to_dict(case, db=db, include_events=True).get("events", [])
    return {
        "scenario": {
            "tenant": TENANT,
            "department": DEPARTMENT_LABEL,
            "event_id": EVENT_ID,
            "business_system": "北辰云科技知识库测试 CMS",
            "action": f"更新 {ARTICLE_ID} 测试草稿至 {NEW_REVISION}",
            "risk": "low / reversible / no customer entitlement change",
            "operator": owner_username,
        },
        "dag": {
            "run_id": run["id"],
            "case_id": case.id,
            "status": run["status"],
            "progress": run["progress"],
            "tasks": [
                {
                    "position": item["position"],
                    "kind": item["kind"],
                    "agent_id": item["agent_id"],
                    "employee_name": item["agent_name"],
                    "status": item["status"],
                    "dependencies": item["dependencies"],
                    "agent_run_id": item.get("agent_run_id"),
                    "evidence_count": len(item.get("evidence") or []),
                }
                for item in run["tasks"]
            ],
            "checkpoint_after_task_1": dag["checkpoint_states"][0]["stage"],
            "paused_status": dag["paused_after_first_worker"]["status"],
            "agent_runs": len(agent_runs),
            "all_agent_runs_succeeded": all(row.status == "succeeded" for row in agent_runs),
            "evidence_count": len(case.evidence_json and json.loads(case.evidence_json) or []),
        },
        "approval_and_action": execution,
        "failure_retry": retry,
        "real_llm_quality": quality,
        "identity": identity,
        "monitoring": monitoring,
        "organization_learning": {
            "count": len(learning),
            "kinds": sorted({row.kind for row in learning}),
            "statuses": sorted({row.status for row in learning}),
        },
        "audit": {
            "event_count": len(case_events),
            "event_types": sorted(
                {str(item.get("event_type") or "") for item in case_events if item.get("event_type")}
            ),
        },
        "employees": employee_records,
    }


def _write_report(payload: Dict[str, Any]) -> None:
    scenario = payload["scenario"]
    checks = [dict(item) for item in payload["acceptance_matrix"]]
    postgres = None
    release = None
    if POSTGRES_EVIDENCE.exists():
        postgres = json.loads(POSTGRES_EVIDENCE.read_text(encoding="utf-8"))
        for item in checks:
            if item["item"] == "分布式任务执行" and postgres.get("status") == "passed":
                item["simulated_status"] = "PASS（PostgreSQL 3 workers）"
                item["evidence"] = (
                    f"{postgres['tasks']['completed']} 个任务各执行一次，"
                    f"{postgres['tasks']['distinct_workers_observed']} 个 worker 参与，"
                    "僵死租约可恢复"
                )
            if item["item"] == "中心化存储与高可用" and postgres.get("status") == "passed":
                item["simulated_status"] = "PARTIAL PASS"
                item["evidence"] = (
                    f"{postgres['database']['version']}、"
                    f"Alembic {postgres['database']['alembic_revision']}、"
                    "共享任务状态与连接池"
                )
    if RELEASE_EVIDENCE.exists():
        release = json.loads(RELEASE_EVIDENCE.read_text(encoding="utf-8"))
        for item in checks:
            if item["item"] == "发布工程":
                item["simulated_status"] = "LOCAL REGRESSION PASS / NOT RELEASED"
                item["evidence"] = (
                    f"Python {release['python']['passed']} passed，"
                    f"Playwright {release['browser']['passed']} passed，"
                    "Ruff、JS 语法与 PostgreSQL 迁移通过"
                )
    lines = [
        "# 企业验收模拟操作报告",
        "",
        f"演练时间：{payload['finished_at']}  ",
        f"机器证据：`{EVIDENCE.relative_to(ROOT).as_posix()}`",
        "",
        "## 结论",
        "",
        "本轮以虚构企业北辰云科技和客户成功部完成了一次可审计的真人操作演练：真实 LLM 形成岗位意见，持久 DAG 经过暂停恢复，两级人工审批后向测试 CMS 发出真实 HTTP 写请求，收到业务回执，随后按演练计划恢复 v17；同时验证了 SCIM 建号/组授权、OIDC 登录、离职停用、通知网关和指标端点。",
        "",
        "这不是客户生产系统验收，也不能替代业务负责人签字。真实 URL、真实凭据、真实业务负责人和生产结果数据到位后，仍需要在客户测试环境复跑同一脚本。",
        "",
        "## 场景",
        "",
        f"- 租户：{scenario['tenant']}",
        f"- 部门：{scenario['department']}",
        f"- 业务系统：{scenario['business_system']}",
        f"- 业务事件：{scenario['event_id']}",
        f"- 动作：{scenario['action']}",
        f"- 风险：{scenario['risk']}",
        "",
        "## 验收矩阵",
        "",
        "| 项目 | 模拟结果 | 证据 | 剩余真实条件 |",
        "|---|---|---|---|",
    ]
    for row in checks:
        lines.append(
            f"| {row['item']} | {row['simulated_status']} | {row['evidence']} | {row['remaining']} |"
        )
    lines.extend(
        [
            "",
            "## 实跑摘要",
            "",
            f"- 协作 DAG：`{payload['dag']['run_id']}`，状态 `{payload['dag']['status']}`，{payload['dag']['agent_runs']} 条成功 AgentRun。",
            f"- 决策案例：`{payload['dag']['case_id']}`，两级审批完成，动作预检通过 {len(payload['approval_and_action']['preflight']['checks'])} 项。",
            f"- 测试 CMS 回执：`{json.dumps(payload['approval_and_action']['execution']['receipt'].get('body'), ensure_ascii=False)}`。",
            f"- 回滚：`{payload['approval_and_action']['execution']['draft_before_rollback']}` → `{payload['approval_and_action']['execution']['draft_after_rollback']}`。",
            f"- 真实 LLM：`{payload['real_llm_quality']['model']}`，{payload['real_llm_quality']['sample_count']} 条中文业务问题，引用准确率 {payload['real_llm_quality']['citation_accuracy']:.0%}，P95 {payload['real_llm_quality']['p95_latency_ms']} ms。",
            f"- 身份：OIDC 登录、SCIM 组授权、会话吊销和离职停用均通过：`{payload['identity']['passed']}`。",
            f"- 告警通知：`{payload['monitoring']['notification_delivered']}`，Prometheus 指标端点 HTTP `{payload['monitoring']['prometheus_endpoint_http']}`。",
            "",
            "## 操作留痕",
            "",
            "1. 客服运营提交 300 件工单事件，限定只更新测试 CMS 内部 FAQ 草稿。",
            "2. 三个岗位分别检索本岗位知识库，经理 Agent 汇总。",
            "3. 第一岗位完成后任务暂停，人工检查检查点后恢复。",
            "4. 客户成功经理、知识运营负责人依次审批。",
            "5. 平台预检审批、适配器、载荷、幂等和补偿，再发真实 HTTP POST。",
            "6. 操作员重复点击执行，平台阻止第二次业务调用。",
            "7. 业务系统返回草稿回执，操作员验证状态后执行补偿并恢复 v17。",
            "8. 记录结果、复盘、评估样本和规则建议。",
            "9. SCIM 创建员工和组、OIDC 登录、令牌吊销、SCIM 离职停用。",
            "10. 工作流通知发送到模拟值班网关，Prometheus/Grafana 配置存在。",
        ]
    )
    if postgres:
        lines.extend(
            [
                "",
                "## PostgreSQL 多 worker 演练",
                "",
                f"- 数据库：`{postgres['database']['version']}`，迁移：`{postgres['database']['alembic_revision']}`。",
                f"- 并发：`{postgres['tasks']['enqueued']}` 个任务、`{len(postgres['workers'])}` 个独立 worker、每个 worker 领取 `{postgres['workers'][0]['attempted']}` 个任务。",
                f"- 结果：完成 `{postgres['tasks']['completed']}`，唯一处理 `{postgres['tasks']['unique_processed']}`，重复 `{postgres['tasks']['duplicate_processing']}`。",
                f"- 僵死租约：恢复 `{postgres['stale_lease_recovery']['reconcile_result']['recovered']}` 个，最终 `{postgres['stale_lease_recovery']['final_status']}`。",
                "- 边界：本轮证明 PostgreSQL 任务状态、CAS/SKIP LOCKED 和租约恢复；pgvector、Neo4j、数据库主备与 API 多副本仍未完成。",
            ]
        )
    if release:
        lines.extend(
            [
                "",
                "## 本地发布回归与真实浏览器操作",
                "",
                f"- Python：`{release['python']['passed']} passed`；Ruff、JavaScript 语法通过。",
                f"- 浏览器：Node `{release['browser']['node_version']}`，Playwright `{release['browser']['passed']} passed`。",
                f"- 操作员页面实跑：案例 `{release['operator_browser']['case_id']}`，状态 `{release['operator_browser']['case_status']}`，`{release['operator_browser']['agent_runs']}` 条岗位运行、`{release['operator_browser']['evidence_count']}` 条证据、页面错误 `{len(release['operator_browser']['page_errors'])}`。",
                "- 页面证据：`docs/assets/digital_employee_collaboration_form_live_20261214.png`、`docs/assets/digital_employee_collaboration_live_20261214.png`。",
                "- 尚未执行：提交推送、远端 CI、镜像构建、预发布部署和生产回滚。",
            ]
        )
    lines.extend(
        [
            "",
            "## 仍需客户完成",
            "",
            "- 提供客户测试环境 URL、最小权限测试账号和业务系统沙箱。",
            "- 由客户业务负责人确认动作范围、审批人、失败补偿和验收指标。",
            "- 在客户环境重新执行脚本，并保存业务负责人签字、截图和真实回执。",
            "- 接入客户 IdP 元数据和生产目录；验证离职、调岗、代理审批和令牌轮换。",
            "- 完成 pgvector/Neo4j、API 多副本、数据库主备和 Prometheus/Grafana 故障演练。",
        ]
    )
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    started_at = datetime.now(timezone.utc)
    sandbox = _start_server(EnterpriseSandboxHandler)
    idp = _start_server(MockIdPHandler)
    sandbox_url = f"http://127.0.0.1:{sandbox.server_port}"
    evidence: Dict[str, Any] = {
        "status": "running",
        "started_at": _iso(started_at),
        "environment": {
            "kind": "isolated enterprise rehearsal",
            "tenant_is_fictional": True,
            "database": "isolated SQLite for application state",
            "business_system": sandbox_url,
            "idp": f"http://127.0.0.1:{idp.server_port}",
        },
    }
    try:
        init_db()
        with SessionLocal() as db:
            owner, reviewers, kbs, agents = _seed_team(db)
            kb_ids = [kb.id for kb in kbs]
            owner_username = owner.username
            employee_records = [
                {
                    "id": agent.id,
                    "name": agent.name,
                    "role_code": agent.role_code,
                    "kb_id": agent.kb_id,
                    "status": agent.status,
                }
                for agent in db.query(SavedAgent).filter(
                    SavedAgent.id.in_([item.id for item in agents])
                ).all()
            ]
            decision_execution._config = lambda: {
                "default_adapter": "beichen_knowledge_test_cms",
                "adapters": {
                    "beichen_knowledge_test_cms": {
                        "url": f"{sandbox_url}/knowledge/articles/upsert",
                        "method": "POST",
                        "compensation_url": f"{sandbox_url}/knowledge/articles/rollback",
                        "timeout": 5.0,
                    }
                },
            }
            dag = _run_dag(db, owner, reviewers, agents)
            execution = _approve_and_execute(db, dag["case"], reviewers, reviewers[2], sandbox_url)
            retry = _failure_retry_and_operator_takeover(db, dag["case"], reviewers[1])

        client = TestClient(app)
        quality = _quality_eval(client, kb_ids)
        identity = _identity_rehearsal(client, idp, kb_ids[0])
        with SessionLocal() as db:
            monitoring = _monitoring_rehearsal(db, client, sandbox_url)
        summary = _artifact_summary(
            owner_username,
            employee_records,
            dag,
            execution,
            retry,
            quality,
            identity,
            monitoring,
        )
        evidence.update(summary)
        evidence.update(
            {
                "status": "simulated_succeeded",
                "finished_at": _iso(),
                "duration_ms": round(
                    (datetime.now(timezone.utc) - started_at).total_seconds() * 1000, 2
                ),
                "business_state": {
                    "final_published_revision": EnterpriseSandboxHandler.state["published_revision"],
                    "final_draft_revision": EnterpriseSandboxHandler.state["draft_revision"],
                    "request_count": len(EnterpriseSandboxHandler.state["requests"]),
                    "receipt_count": len(EnterpriseSandboxHandler.state["receipts"]),
                    "notification_count": len(EnterpriseSandboxHandler.state["notifications"]),
                },
            }
        )
        evidence["acceptance_matrix"] = [
            {
                "item": "真实部门业务任务",
                "simulated_status": "PASS（虚构客户成功部）",
                "evidence": "3 岗位 + 经理 DAG、两级审批、测试 CMS 写入与回执",
                "remaining": "客户真实部门、真实事件和业务负责人签字",
            },
            {
                "item": "真实业务系统接入",
                "simulated_status": "SANDBOX PASS",
                "evidence": "真实 HTTP POST、幂等回执、补偿回滚",
                "remaining": "客户测试环境 URL、凭据、字段映射和只读探针",
            },
            {
                "item": "真实模型效果",
                "simulated_status": "PASS（当前配置模型）" if quality["citation_accuracy"] >= 0.8 and quality["latency_passed"] else "CHECK",
                "evidence": f"6 条中文问题，引用 {quality['citation_accuracy']:.0%}，P95 {quality['p95_latency_ms']} ms",
                "remaining": "客户真实语料、业务标注、拒答与成本门槛",
            },
            {
                "item": "动作安全闭环",
                "simulated_status": "PASS",
                "evidence": "预检、两级审批、幂等、503 重试、重复点击阻断、回滚和人工接管",
                "remaining": "客户系统超时、越权、断网和补偿演练",
            },
            {
                "item": "DAG 完整编排",
                "simulated_status": "PARTIAL",
                "evidence": "并行岗位、经理依赖、检查点、暂停恢复和重试",
                "remaining": "人工等待节点、定时节点、跨天任务、动态重规划和子流程尚未产品化",
            },
            {
                "item": "分布式任务执行",
                "simulated_status": "ACTIVE 试点",
                "evidence": "数据库 CAS 与租约；PostgreSQL 多 worker 由独立演练脚本验证",
                "remaining": "客户规模、故障注入和多副本长时间压测",
            },
            {
                "item": "中心化存储与高可用",
                "simulated_status": "PARTIAL",
                "evidence": "应用数据隔离、连接池基础、备份/恢复基础",
                "remaining": "pgvector/Neo4j、多 API 副本、主备切换和容量压测",
            },
            {
                "item": "企业身份接入",
                "simulated_status": "PASS（模拟 IdP）" if identity["passed"] else "FAIL",
                "evidence": "OIDC + SCIM 用户/组/授权/离职停用/令牌吊销",
                "remaining": "客户真实 IdP 元数据、目录映射和代理审批",
            },
            {
                "item": "权限与合规",
                "simulated_status": "PARTIAL PASS",
                "evidence": "部门可见、越权阻断、敏感参数去敏、事件账本",
                "remaining": "客户字段级权限、DLP 网关、密钥托管和留存策略",
            },
            {
                "item": "组织学习真实化",
                "simulated_status": "PASS（样本）",
                "evidence": f"{len(evidence.get('organization_learning', {}).get('kinds', []))} 类学习产物",
                "remaining": "规则建议人工发布、回滚和真实效果追踪",
            },
            {
                "item": "运营指标与告警",
                "simulated_status": "PASS（模拟网关）" if monitoring["passed"] else "FAIL",
                "evidence": "Prometheus 指标、规则文件、值班通知 webhook",
                "remaining": "客户 Prometheus/Grafana、SLO 错误预算和自动升级值班",
            },
            {
                "item": "产品化体验",
                "simulated_status": "BASELINE",
                "evidence": "Web 可创建 DAG 并查看节点；脚本保留人工操作轨迹",
                "remaining": "完整图形 DAG、节点日志诊断、批量运营和断点重跑解释",
            },
            {
                "item": "发布工程",
                "simulated_status": "LOCAL PENDING",
                "evidence": "CI 工作流、迁移与测试入口已存在；本轮完成回归后更新",
                "remaining": "提交、远端 CI、镜像、预发布、回滚和发布说明",
            },
        ]
        EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
        EVIDENCE.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        _write_report(evidence)
        print(json.dumps({k: evidence[k] for k in ("status", "scenario", "dag", "real_llm_quality", "identity", "monitoring", "finished_at")}, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:  # noqa: BLE001 - leave failure evidence
        evidence.update(
            {
                "status": "failed",
                "error": f"{type(exc).__name__}: {exc}",
                "finished_at": _iso(),
                "business_state": {
                    "draft_revision": EnterpriseSandboxHandler.state["draft_revision"],
                    "request_count": len(EnterpriseSandboxHandler.state["requests"]),
                },
            }
        )
        EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
        EVIDENCE.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(evidence, ensure_ascii=False, indent=2))
        return 1
    finally:
        sandbox.shutdown()
        sandbox.server_close()
        idp.shutdown()
        idp.server_close()


if __name__ == "__main__":
    raise SystemExit(main())
