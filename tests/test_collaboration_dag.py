from __future__ import annotations

import json
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.routes import collaboration_runs as collaboration_routes
from src.collaboration_runs import (
    collaboration_run_to_dict,
    create_collaboration_run,
    process_collaboration_run,
    set_collaboration_run_status,
)
from src.db.models import (
    AgentRun,
    Base,
    CollaborationRun,
    CollaborationTask,
    DecisionCase,
    KnowledgeBase,
    OrganizationLearning,
    SavedAgent,
    User,
)
from src.decision_cases import create_decision_case, record_decision_outcome, review_decision_case
from src.decision_execution import (
    decision_action_proposal,
    execute_decision_case,
    preflight_decision_case,
)
from src.organization_memory import capture_decision_learning
from src.utils import utcnow


def _session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)()


def _user(user_id: str, *, role: str = "editor", department: str = "ops") -> User:
    return User(
        id=user_id,
        username=user_id,
        email=f"{user_id}@example.com",
        role=role,
        department=department,
        is_admin=role == "admin",
        is_active=True,
    )


def _team(db):
    owner = _user("owner")
    reviewer = _user("reviewer", role="admin", department="risk")
    db.add_all([owner, reviewer])
    kbs = [
        KnowledgeBase(
            id=f"kb-{index}",
            user_id=owner.id,
            name=f"岗位库 {index}",
            collection_name=f"collection-{index}",
        )
        for index in range(3)
    ]
    db.add_all(kbs)
    agents = [
        SavedAgent(
            id=f"agent-{index}",
            user_id=owner.id,
            kb_id=kbs[index].id,
            name=f"数字员工 {index}",
            role_code=f"worker-{index}",
            department="ops",
            instructions=f"岗位 {index} 的职责说明",
            status="active",
            max_steps=5,
        )
        for index in range(3)
    ]
    db.add_all(agents)
    db.commit()
    return owner, reviewer, agents


class _Pipeline:
    def __init__(self, answer: str):
        self.answer_text = answer

    def answer(self, *_args, **_kwargs):
        return SimpleNamespace(
            answer=self.answer_text,
            sources=[
                {
                    "source": "协作规范.md",
                    "snippet": "高风险动作必须先取得人工审批，并保留回执与补偿方案。",
                    "score": 0.91,
                }
            ],
            raw_hits=[],
            verification={},
        )


def test_collaboration_dag_checkpoints_resumes_and_creates_reviewed_case():
    with _session() as db:
        owner, _reviewer, agents = _team(db)
        run = create_collaboration_run(
            db,
            user=owner,
            title="企业知识库分批发布评审",
            question="两周内能否全公司发布？",
            event_summary="当前只有内测反馈，容量压测与回滚演练未完成。",
            decision_type="release_review",
            risk_level="high",
            employee_ids=[agent.id for agent in agents[:2]],
            manager_agent_id=agents[2].id,
            execution_adapter="release_sandbox",
            execution_payload={"cohort": "internal", "rollback_plan": "disable-flag"},
            source_event_id="release-event-1",
        )
        initial = collaboration_run_to_dict(db, run)
        assert [item["status"] for item in initial["tasks"]] == [
            "ready",
            "ready",
            "pending",
        ]
        assert initial["tasks"][2]["dependencies"] == [0, 1]
        assert initial["tasks"][2]["kind"] == "manager"

        pipeline = _Pipeline("不具备全量发布条件，必须转人工审批后分批灰度。")
        run = process_collaboration_run(
            db,
            run_id=run.id,
            pipeline=pipeline,
            max_steps=1,
            worker_id="worker-a",
        )
        assert run.status == "running"
        assert db.query(AgentRun).count() == 1

        run = process_collaboration_run(
            db,
            run_id=run.id,
            pipeline=pipeline,
            max_steps=1,
            worker_id="worker-b",
        )
        assert db.query(AgentRun).count() == 2

        run = process_collaboration_run(
            db,
            run_id=run.id,
            pipeline=pipeline,
            worker_id="worker-c",
        )
        assert run.status == "succeeded"
        assert run.progress == 1.0
        assert run.case_id
        assert db.query(AgentRun).filter(AgentRun.case_id == run.case_id).count() == 3
        assert all(
            json.loads(row.metadata_json)["collaboration_run_id"] == run.id
            for row in db.query(AgentRun).filter(AgentRun.case_id == run.case_id).all()
        )
        case = db.query(DecisionCase).filter(DecisionCase.id == run.case_id).one()
        assert case.status == "pending_review"
        assert case.risk_level == "high"
        assert case.execution_adapter == "release_sandbox"
        assert json.loads(case.execution_payload_json)["rollback_plan"] == "disable-flag"
        assert run.output_json
        assert len(json.loads(run.output_json)["findings"]) == 3


def test_collaboration_dag_pause_resume_and_retry_controls():
    with _session() as db:
        owner, _reviewer, agents = _team(db)
        run = create_collaboration_run(
            db,
            user=owner,
            title="暂停恢复验证",
            question="是否进入灰度？",
            decision_type="release_review",
            employee_ids=[agents[0].id],
        )
        run = set_collaboration_run_status(db, run_id=run.id, action="pause")
        assert run.status == "paused"
        assert process_collaboration_run(db, run_id=run.id).status == "paused"
        run = set_collaboration_run_status(db, run_id=run.id, action="resume")
        assert run.status == "pending"
        run.lease_owner = "worker-a"
        run.lease_expires_at = utcnow() + timedelta(minutes=5)
        db.commit()
        blocked = process_collaboration_run(db, run_id=run.id, worker_id="worker-b")
        assert blocked.lease_owner == "worker-a"
        assert db.query(AgentRun).count() == 0
        run.lease_owner = None
        run.lease_expires_at = None
        db.commit()
        run = process_collaboration_run(db, run_id=run.id, pipeline=_Pipeline("建议灰度。"))
        assert run.status == "succeeded"
        assert db.query(CollaborationRun).filter_by(id=run.id).one().case_id


def test_collaboration_dag_recovers_task_left_running_by_dead_worker():
    with _session() as db:
        owner, _reviewer, agents = _team(db)
        run = create_collaboration_run(
            db,
            user=owner,
            title="进程中断恢复",
            question="是否进入灰度？",
            decision_type="release_review",
            employee_ids=[agents[0].id],
        )
        task = db.query(CollaborationTask).filter_by(run_id=run.id).one()
        task.status = "running"
        task.attempts = 1
        run.status = "running"
        run.lease_owner = "dead-worker"
        run.lease_expires_at = None
        db.commit()

        recovered = process_collaboration_run(
            db,
            run_id=run.id,
            pipeline=_Pipeline("建议灰度。"),
            worker_id="recovery-worker",
        )

        assert recovered.status == "succeeded", recovered.error_summary
        task = db.query(CollaborationTask).filter_by(run_id=run.id).one()
        assert task.attempts == 2
        assert task.error_summary is None


def test_collaboration_run_api_exposes_dag_and_controls(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as db:
        owner, _reviewer, agents = _team(db)

    app = FastAPI()
    app.include_router(collaboration_routes.router)

    def get_db():
        with factory() as db:
            yield db

    def current_user():
        with factory() as db:
            return db.query(User).filter(User.id == owner.id).one()

    app.dependency_overrides[collaboration_routes.get_db] = get_db
    app.dependency_overrides[collaboration_routes.require_editor] = current_user
    app.dependency_overrides[collaboration_routes.require_viewer] = current_user
    monkeypatch.setattr(collaboration_routes, "_advance_in_background", lambda _run_id: None)

    with TestClient(app) as client:
        created = client.post(
            "/api/v1/collaboration-runs",
            json={
                "title": "API DAG",
                "question": "是否发布？",
                "decision_type": "release_review",
                "employee_ids": [agents[0].id, agents[1].id],
                "manager_agent_id": agents[2].id,
                "auto_start": False,
            },
        )
        assert created.status_code == 201, created.text
        payload = created.json()
        run_id = payload["id"]
        assert payload["progress"] == 0.0
        assert len(payload["tasks"]) == 3

        listed = client.get("/api/v1/collaboration-runs")
        assert listed.status_code == 200
        assert listed.json()["total"] == 1

        metrics = client.get("/api/v1/collaboration-runs/metrics/summary")
        assert metrics.status_code == 200
        assert metrics.json()["total"] == 1

        paused = client.post(f"/api/v1/collaboration-runs/{run_id}/pause")
        assert paused.status_code == 200
        assert paused.json()["status"] == "paused"

        resumed = client.post(f"/api/v1/collaboration-runs/{run_id}/resume")
        assert resumed.status_code == 200
        assert resumed.json()["status"] == "pending"

        detail = client.get(f"/api/v1/collaboration-runs/{run_id}")
        assert detail.status_code == 200
        assert detail.json()["tasks"][2]["kind"] == "manager"


def test_execution_preflight_rejects_high_risk_missing_compensation_and_redacts(monkeypatch):
    monkeypatch.setattr(
        "src.decision_execution._config",
        lambda: {
            "adapters": {
                "crm": {
                    "url": "http://crm.internal.example/actions",
                    "method": "POST",
                }
            }
        },
    )
    with _session() as db:
        owner, _reviewer, _agents = _team(db)
        case = create_decision_case(
            db,
            created_by=owner.id,
            title="更新客户状态",
            decision_type="crm_update",
            question="是否更新客户状态？",
            risk_level="high",
            action_mode="manual",
            requires_approval=False,
            execution_adapter="crm",
            execution_payload={"customer": "C-1", "api_token": "plain-secret"},
        )
        result = preflight_decision_case(db, row=case)
        proposal = decision_action_proposal(db, row=case)
        checks = {item["name"]: item["ok"] for item in result["checks"]}
        assert result["ok"] is False
        assert checks["compensation_plan"] is False
        assert result["payload_preview"]["api_token"] == "***"
        assert proposal["state"] == "awaiting_approval"
        assert proposal["parameters"]["api_token"] == "***"
        assert proposal["idempotency_key"] == f"decision:{case.id}"


class _BusinessHandler(BaseHTTPRequestHandler):
    requests = []

    def do_POST(self):  # noqa: N802 - stdlib handler contract
        size = int(self.headers.get("Content-Length", "0") or 0)
        body = self.rfile.read(size)
        self.requests.append(
            {
                "path": self.path,
                "idempotency_key": self.headers.get("Idempotency-Key"),
                "body": json.loads(body or b"{}"),
            }
        )
        payload = json.dumps(
            {"ok": True, "business_id": "CHG-9001", "path": self.path}
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, _format, *_args):
        return


def test_approved_dag_case_executes_real_http_action_and_creates_learning(monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _BusinessHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setattr(
        "src.decision_execution._config",
        lambda: {
            "default_adapter": "release_sandbox",
            "adapters": {
                "release_sandbox": {
                    "url": f"{base_url}/changes",
                    "method": "POST",
                    "compensation_url": f"{base_url}/changes/reverse",
                    "timeout": 5,
                }
            },
        },
    )
    try:
        with _session() as db:
            owner, reviewer, agents = _team(db)
            run = create_collaboration_run(
                db,
                user=owner,
                title="知识库灰度变更",
                question="是否创建 5% 灰度变更？",
                decision_type="release_review",
                risk_level="high",
                employee_ids=[agents[0].id],
                execution_adapter="release_sandbox",
                execution_payload={
                    "cohort": "internal-5pct",
                    "approval_ticket": "CAB-1001",
                },
                execution_idempotency_key="dag-release-1001",
            )
            run = process_collaboration_run(
                db,
                run_id=run.id,
                pipeline=_Pipeline("建议补齐回滚演练后执行 5% 灰度。"),
            )
            case = db.query(DecisionCase).filter_by(id=run.case_id).one()
            case = review_decision_case(
                db,
                row=case,
                reviewer=reviewer,
                action="approve",
                note="容量证据可接受，先灰度 5%",
            )
            case = review_decision_case(
                db,
                row=case,
                reviewer=reviewer,
                action="approve",
                note="风险复核通过",
            )
            assert case.status == "approved"
            preflight = preflight_decision_case(db, row=case)
            assert preflight["ok"] is True, preflight
            assert preflight["dry_run"] is True
            assert preflight["payload_preview"]["cohort"] == "internal-5pct"

            case = execute_decision_case(db, row=case, actor_id=reviewer.id)
            assert case.execution_status == "succeeded"
            receipt = json.loads(case.execution_receipt_json)
            assert receipt["body"]["business_id"] == "CHG-9001"
            assert _BusinessHandler.requests[-1]["path"] == "/changes"
            assert _BusinessHandler.requests[-1]["idempotency_key"] == "dag-release-1001"

            request_count = len(_BusinessHandler.requests)
            duplicate = execute_decision_case(db, row=case, actor_id=reviewer.id)
            assert duplicate.execution_status == "succeeded"
            assert len(_BusinessHandler.requests) == request_count

            case = record_decision_outcome(
                db,
                row=case,
                outcome_status="succeeded",
                summary="5% 灰度发布成功，错误率未越过护栏指标",
                metrics={"error_rate": 0.002, "p95_ms": 380},
                actor_id=reviewer.id,
            )
            learning = capture_decision_learning(db, row=case)
            assert learning["created"] >= 3
            kinds = {
                row.kind
                for row in db.query(OrganizationLearning).filter_by(case_id=case.id).all()
            }
            assert {"retrospective", "eval_sample"} <= kinds
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
