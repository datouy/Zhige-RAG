from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from api.routes import organization as organization_routes
from src import collaboration_runs as collaboration_runs_module
from src.agent_orchestration import CollaborationResult
from src.collaboration_runs import (
    CollaborationRunError,
    process_collaboration_run,
    set_collaboration_run_status,
)
from src.company_operating_model import (
    load_company_model,
    organization_snapshot,
    role_organization_metadata,
)
from src.company_workflow import (
    build_company_workflow_plan,
    create_company_rework_task,
    create_company_workflow_run,
    parse_task_instruction,
)
from src.db.database import get_db
from src.db.models import (
    AgentRun,
    Base,
    CollaborationRun,
    CollaborationTask,
    DecisionCase,
    KnowledgeBase,
    SavedAgent,
    User,
)
from src.decision_auto import DecisionDraft
from src.organization_service import _short_text, organization_overview
from src.utils import utcnow


ROOT = Path(__file__).resolve().parent.parent
ROLE_DIR = ROOT / "config" / "digital_employees"


def _role_config(role_code: str) -> dict:
    return json.loads(
        (ROLE_DIR / f"{role_code.replace('-', '_')}.json").read_text(encoding="utf-8")
    )


def _factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def _seed_company(factory):
    model = load_company_model()
    levels = {item["code"]: item for item in model["levels"]}
    roles = organization_snapshot(model)["roles"]
    with factory() as db:
        user = User(
            id="org-user",
            username="org-user",
            email="org@example.com",
            role="admin",
            department="technology_data",
            is_admin=True,
            is_active=True,
        )
        db.add(user)
        dept_kbs = {}
        for department in model["departments"]:
            kb = KnowledgeBase(
                id=f"kb-{department['code']}",
                user_id=user.id,
                name=f"{department['name']}知识库",
                collection_name=f"collection-{department['code']}",
                doc_count=3,
                chunk_count=9,
                is_default=False,
            )
            db.add(kb)
            dept_kbs[department["code"]] = kb.id
        for role in roles:
            role_code = str(role["role_code"])
            cfg = _role_config(role_code)
            organization = role_organization_metadata(model, role_code)
            department = str(organization["department_code"])
            scope = dict(cfg.get("scope") or {})
            scope["organization"] = organization
            scope["routing"] = cfg.get("routing") or {}
            db.add(
                SavedAgent(
                    id=f"agent-{role_code}",
                    user_id=user.id,
                    kb_id=dept_kbs[department],
                    name=f"{role['name']}数字员工",
                    role_code=role_code,
                    department=department,
                    instructions=str(cfg.get("instructions") or role["name"]),
                    allowed_tools_json=json.dumps(cfg.get("builtin_tools") or [], ensure_ascii=False),
                    scope_json=json.dumps(scope, ensure_ascii=False),
                    status="active",
                    max_steps=int(cfg.get("max_steps") or 5),
                )
            )
        db.add(
            SavedAgent(
                id="agent-legacy",
                user_id=user.id,
                kb_id=dept_kbs["technology_data"],
                name="旧版财务风险官数字员工",
                role_code="legacy-finance-risk",
                department="technology_data",
                instructions="历史保留岗位",
                status="active",
            )
        )
        db.commit()
        return user.id, model, levels


def test_organization_overview_reports_full_structure_and_staffing():
    factory = _factory()
    user_id, _model, _levels = _seed_company(factory)
    with factory() as db:
        user = db.query(User).filter(User.id == user_id).one()
        overview = organization_overview(db, user)
        assert overview["model"]["valid"] is True
        assert overview["summary"]["department_count"] == 7
        assert overview["summary"]["total_roles"] == 38
        assert overview["summary"]["staffed_roles"] == 38
        assert overview["summary"]["active_roles"] == 38
        assert overview["summary"]["ready_departments"] == 7
        assert overview["summary"]["active_employees"] == 38
        assert overview["summary"]["unmodeled_employees"] == 1
        assert overview["decision_body"]["employee"]["name"] == "经营管理委员会数字员工"
        assert all(item["ready"] for item in overview["departments"])
        assert len(overview["employees"]) == 38
        assert all("activity" in employee for employee in overview["employees"])
        assert all(employee["department_code"] for employee in overview["employees"])
        assert overview["approval_queue"] == []
        serialized = json.dumps(overview, ensure_ascii=False)
        assert "instructions" not in serialized
        assert "password" not in serialized.lower()

        run = CollaborationRun(
            id="company-run",
            user_id=user_id,
            title="RAG 上线评估",
            question="评估 RAG 上线",
            decision_type="company_task_intake",
            status="running",
            stage="running_tasks",
            progress=0.5,
            input_json=json.dumps({"workflow_mode": "company_hierarchy"}),
        )
        db.add(run)
        db.add_all(
            [
                CollaborationTask(
                    run_id=run.id,
                    position=0,
                    agent_id="agent-management-committee",
                    task="受理任务",
                    status="succeeded",
                ),
                CollaborationTask(
                    run_id=run.id,
                    position=1,
                    agent_id="agent-pmo-executive",
                    task="形成项目章程",
                    status="pending",
                ),
            ]
        )
        db.commit()
        overview = organization_overview(db, user)
        assert overview["summary"]["company_runs"]["total"] == 1
        assert overview["summary"]["company_runs"]["active"] == 1
        assert overview["recent_runs"][0]["task_count"] == 2
        assert overview["recent_runs"][0]["succeeded_tasks"] == 1


def test_organization_overview_aggregates_activity_and_pending_approvals():
    factory = _factory()
    user_id, _model, _levels = _seed_company(factory)
    with factory() as db:
        db.add_all(
            [
                AgentRun(
                    id="activity-ok",
                    agent_id="agent-algorithm-engineer",
                    user_id=user_id,
                    status="succeeded",
                    input_text="评估检索召回",
                    started_at=utcnow(),
                ),
                AgentRun(
                    id="activity-failed",
                    agent_id="agent-algorithm-engineer",
                    user_id=user_id,
                    status="failed",
                    input_text="评估检索延迟",
                    started_at=utcnow(),
                ),
            ]
        )
        run = CollaborationRun(
            id="company-run-review",
            user_id=user_id,
            title="RAG 上线审批",
            question="评估 RAG 上线",
            decision_type="company_task_intake",
            risk_level="high",
            status="succeeded",
            stage="awaiting_review",
            progress=1.0,
            input_json=json.dumps({"workflow_mode": "company_hierarchy"}),
        )
        case = DecisionCase(
            id="case-company-review",
            created_by=user_id,
            title="RAG 上线审批",
            decision_type="company_task_intake",
            question="评估 RAG 上线",
            risk_level="high",
            status="pending_review",
            recommendation="建议上线前补充回滚演练与容量证据。",
            approval_chain_json=json.dumps(
                [{"step": 0, "label": "部门负责人复核", "required": True}],
                ensure_ascii=False,
            ),
        )
        db.add_all([run, case])
        db.flush()
        run.case_id = case.id
        db.add_all(
            [
                CollaborationTask(
                    run_id=run.id,
                    position=0,
                    agent_id="agent-algorithm-engineer",
                    task="检查检索召回与评测",
                    status="succeeded",
                ),
                CollaborationTask(
                    run_id=run.id,
                    position=1,
                    agent_id="agent-backend-engineer",
                    task="检查接口、容量与回滚",
                    status="pending",
                ),
            ]
        )
        db.commit()

        user = db.query(User).filter(User.id == user_id).one()
        overview = organization_overview(db, user)
        employees = {item["id"]: item for item in overview["employees"]}
        algorithm = employees["agent-algorithm-engineer"]["activity"]
        backend = employees["agent-backend-engineer"]["activity"]
        assert algorithm["runs_30d"] == 2
        assert algorithm["succeeded_30d"] == 1
        assert algorithm["failed_30d"] == 1
        assert algorithm["success_rate_30d"] == 0.5
        assert algorithm["completed_company_tasks"] == 1
        assert algorithm["last_active_at"] is not None
        assert backend["active_company_tasks"] == 1
        assert len(algorithm["recent_activity"]) == 2
        assert any("评估检索召回" in item["summary"] for item in algorithm["recent_activity"])

        recent = overview["recent_runs"][0]
        assert recent["case_status"] == "pending_review"
        assert recent["needs_review"] is True
        assert overview["summary"]["company_runs"]["pending_approvals"] == 1
        assert overview["summary"]["company_runs"]["awaiting_review"] == 1
        assert overview["summary"]["company_runs"]["workflow_completed"] == 0
        assert overview["summary"]["pending_approvals"] == 1
        assert overview["summary"]["pending_approval_items"] == 1
        assert len(overview["approval_queue"]) == 1
        queue_item = overview["approval_queue"][0]
        assert queue_item["case_id"] == "case-company-review"
        assert queue_item["run_id"] == "company-run-review"
        assert queue_item["title"] == "RAG 上线审批"
        assert queue_item["status"] == "pending_review"
        assert queue_item["source_kind"] == "company_run"
        assert queue_item["can_review"] is True
        assert queue_item["created_at"] == recent["created_at"]
        assert queue_item["updated_at"] == recent["updated_at"]


def test_organization_overview_unifies_decision_inbox_and_private_activity():
    factory = _factory()
    user_id, _model, _levels = _seed_company(factory)
    with factory() as db:
        other = User(
            id="other-user",
            username="other-user",
            email="other@example.com",
            role="viewer",
            department="technology_data",
            is_admin=False,
            is_active=True,
        )
        db.add(other)
        db.add_all(
            [
                AgentRun(
                    id="own-run",
                    agent_id="agent-algorithm-engineer",
                    user_id=user_id,
                    status="succeeded",
                    input_text=(
                        "依赖任务 7（员工 3740688e-fb62-4f2a-b945-e393d3da5a10）：\n"
                        "**结论：复盘本周客户投诉并给出三个改进建议。**\n"
                        "任务理解\n"
                        "【公司四层工作流｜D1｜decision｜战略与项目管理部】\n"
                        + "客户投诉与改进建议。" * 12
                    ),
                    started_at=utcnow(),
                ),
                AgentRun(
                    id="other-run",
                    agent_id="agent-algorithm-engineer",
                    user_id="other-user",
                    status="succeeded",
                    input_text="另一位用户的私密任务内容不应出现在组织总览。",
                    started_at=utcnow(),
                ),
                DecisionCase(
                    id="standalone-decision",
                    created_by=user_id,
                    title="推荐模型 V2 灰度审批",
                    decision_type="business_event",
                    question="是否允许 V2 灰度 5%？",
                    risk_level="high",
                    status="pending_review",
                    visibility="private",
                    source_channel="event_api",
                    sla_due_at=utcnow(),
                    approval_chain_json=json.dumps(
                        [{"step": 0, "label": "模型负责人复核"}],
                        ensure_ascii=False,
                    ),
                ),
            ]
        )
        db.commit()

        user = db.query(User).filter(User.id == user_id).one()
        overview = organization_overview(db, user)
        queue_item = next(
            item for item in overview["approval_queue"]
            if item["case_id"] == "standalone-decision"
        )
        assert queue_item["run_id"] is None
        assert queue_item["source_kind"] == "decision_case"
        assert queue_item["can_review"] is True
        assert queue_item["sla_overdue"] is True
        assert queue_item["current_step_label"] == "模型负责人复核"
        assert overview["summary"]["pending_approvals"] == 1
        assert overview["summary"]["pending_approval_items"] == 1

        algorithm = next(
            item for item in overview["employees"]
            if item["id"] == "agent-algorithm-engineer"
        )
        recent = algorithm["activity"]["recent_activity"]
        assert len(recent) == 1
        assert recent[0]["id"] == "own-run"
        assert "客户投诉" in recent[0]["summary"]
        assert "3740688e" not in recent[0]["summary"]
        assert "**" not in recent[0]["summary"]
        assert "任务理解" not in recent[0]["summary"]
        assert "【公司四层工作流" not in recent[0]["summary"]
        assert recent[0]["summary"].startswith("结论：")
        assert len(recent[0]["summary"]) <= 140
        assert "另一位用户" not in json.dumps(overview, ensure_ascii=False)

        standalone = db.query(DecisionCase).filter(DecisionCase.id == "standalone-decision").one()
        standalone.status = "approved"
        db.commit()
        updated = organization_overview(db, user)
        assert updated["summary"]["pending_approvals"] == 0
        assert updated["summary"]["pending_approval_items"] == 0
        assert updated["approval_queue"] == []


def test_short_text_removes_system_metadata_and_keeps_business_summary():
    summary = _short_text(
        "对客服 FAQ 进行季度复盘\n"
        "任务理解\n"
        "依赖任务 12（员工 3740688e-fb62-4f2a-b945-e393d3da5a10）：\n"
        "**结论：更新 3 条高频问答，并保留 1 项待确认风险。[3]**\n"
        "[[COMPANY_WORKFLOW]]{\"stage\":\"D1\"}\n"
    )

    assert summary.startswith("对客服 FAQ 进行季度复盘 结论：更新 3 条高频问答")
    assert "任务理解" not in summary
    assert "3740688e" not in summary
    assert "COMPANY_WORKFLOW" not in summary
    assert "**" not in summary
    assert "[3]" not in summary
    assert len(summary) <= 140


def test_organization_api_returns_the_same_overview():
    factory = _factory()
    user_id, _model, _levels = _seed_company(factory)
    app = FastAPI()
    app.include_router(organization_routes.router)

    def override_db():
        with factory() as db:
            yield db

    def override_user():
        with factory() as db:
            return db.query(User).filter(User.id == user_id).one()

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[organization_routes.require_viewer] = override_user
    with TestClient(app) as client:
        response = client.get("/api/v1/organization")
        assert response.status_code == 200
        data = response.json()
        assert data["summary"]["total_roles"] == 38
        assert len(data["departments"]) == 7


def test_company_plan_can_assign_multiple_relevant_workers_to_one_package():
    factory = _factory()
    user_id, _model, _levels = _seed_company(factory)
    with factory() as db:
        user = db.query(User).filter(User.id == user_id).one()
        plan = build_company_workflow_plan(
            db,
            user,
            "请完成 RAG 检索系统上线评估：算法工程师检查模型检索召回和评测，"
            "后端工程师检查服务接口、延迟容量和回滚。",
        )
        tech = next(
            item for item in plan.departments if item.department_code == "technology_data"
        )
        assert tech.middle.role_code == "engineering-manager"
        assert tech.workers[0].role_code in {"algorithm-engineer", "backend-engineer"}
        assert {"algorithm-engineer", "backend-engineer"} <= {
            worker.role_code for worker in tech.workers
        }
        assert len(tech.workers) <= 3


def test_company_workflow_builds_multi_worker_dag_and_fans_out_rework():
    factory = _factory()
    user_id, model, _levels = _seed_company(factory)
    with factory() as db:
        user = db.query(User).filter(User.id == user_id).one()
        run = create_company_workflow_run(
            db,
            user=user,
            title="RAG 系统上线评估",
            question=(
                "请完成 RAG 检索系统上线评估：算法工程师检查模型检索召回和评测，"
                "后端工程师检查服务接口、延迟容量和回滚。"
            ),
        )
        tasks = (
            db.query(CollaborationTask)
            .filter(CollaborationTask.run_id == run.id)
            .order_by(CollaborationTask.position.asc())
            .all()
        )
        parsed = [parse_task_instruction(task.task) for task in tasks]
        stages = [metadata.get("stage") for metadata, _instruction in parsed]
        assert stages[:3] == ["D1", "D2", "D3"]
        first_design_index = stages.index("E2")
        assert first_design_index >= 4
        assert stages[3:first_design_index] == ["E1"] * (first_design_index - 3)
        assert stages[-1] == "E3"
        department_codes = {
            item["department_code"] for item in json.loads(run.input_json)["departments"]
        }
        assert "technology_data" in department_codes
        assert "knowledge_quality" in department_codes
        assert "strategy_pmo" not in department_codes

        tech_workers = [
            task
            for task, (metadata, _instruction) in zip(tasks, parsed)
            if metadata.get("stage") == "W1"
            and metadata.get("department_code") == "technology_data"
        ]
        assert len(tech_workers) >= 2
        package = next(
            task
            for task, (metadata, _instruction) in zip(tasks, parsed)
            if metadata.get("stage") == "P1"
            and metadata.get("department_code") == "technology_data"
        )
        review = next(
            task
            for task, (metadata, _instruction) in zip(tasks, parsed)
            if metadata.get("stage") == "M1"
            and metadata.get("department_code") == "technology_data"
        )
        for worker in tech_workers:
            assert json.loads(worker.dependencies_json) == [package.position]
        assert json.loads(review.dependencies_json) == [task.position for task in tech_workers]

        report = next(
            task
            for task, (metadata, _instruction) in zip(tasks, parsed)
            if metadata.get("stage") == "E3"
        )
        old_report_dependencies = json.loads(report.dependencies_json)
        assert review.position in old_report_dependencies

        review.output_text = "验收结论：打回\n请补充回滚演练与容量压测证据。"
        new_review = create_company_rework_task(
            db,
            run=run,
            review_task=review,
            tasks=tasks,
        )
        assert new_review is not None
        all_tasks = (
            db.query(CollaborationTask)
            .filter(CollaborationTask.run_id == run.id)
            .order_by(CollaborationTask.position.asc())
            .all()
        )
        new_tasks = [task for task in all_tasks if task.position > tasks[-1].position]
        rework_tasks = [
            task
            for task in new_tasks
            if parse_task_instruction(task.task)[0].get("stage") == "W2"
            and parse_task_instruction(task.task)[0].get("department_code") == "technology_data"
        ]
        assert len(rework_tasks) == len(tech_workers)
        review_metadata, _ = parse_task_instruction(new_review.task)
        assert review_metadata.get("stage") == "M1"
        assert review_metadata.get("cycle") == 1
        assert json.loads(new_review.dependencies_json) == [task.position for task in rework_tasks]
        db.refresh(report)
        updated_report_dependencies = json.loads(report.dependencies_json)
        assert new_review.position in updated_report_dependencies
        assert review.position not in updated_report_dependencies


def test_process_company_run_honors_pause_during_inflight_model_call(monkeypatch):
    factory = _factory()
    user_id, _model, _levels = _seed_company(factory)
    with factory() as db:
        user = db.query(User).filter(User.id == user_id).one()
        run = create_company_workflow_run(
            db,
            user=user,
            title="pause-control",
            question="检查客服 FAQ 重复咨询并优化知识库",
        )
        run_id = run.id
        calls = {"count": 0}

        def fake_collaborate(_db, **_kwargs):
            calls["count"] += 1
            with factory() as control:
                set_collaboration_run_status(
                    control,
                    run_id=run_id,
                    action="pause",
                )
            return CollaborationResult(
                draft=DecisionDraft(
                    evidence=[],
                    options=[],
                    recommendation="已完成节点输出",
                    decision_basis="pause-test",
                    risk_level="low",
                    source="test",
                ),
                run_ids=["run-pause-test"],
            )

        monkeypatch.setattr(
            collaboration_runs_module,
            "collaborate_on_decision",
            fake_collaborate,
        )
        process_collaboration_run(db, run_id=run_id, worker_id="pause-worker")
        db.expire_all()
        stored = db.query(CollaborationRun).filter(CollaborationRun.id == run_id).one()
        tasks = (
            db.query(CollaborationTask)
            .filter(CollaborationTask.run_id == run_id)
            .order_by(CollaborationTask.position.asc())
            .all()
        )
        assert stored.status == "paused"
        assert calls["count"] == 1
        assert tasks[0].status == "succeeded"
        assert tasks[0].output_text == "已完成节点输出"
        assert all(task.status != "succeeded" for task in tasks[1:])


def test_process_company_run_honors_cancel_during_inflight_model_call(monkeypatch):
    factory = _factory()
    user_id, _model, _levels = _seed_company(factory)
    with factory() as db:
        user = db.query(User).filter(User.id == user_id).one()
        run = create_company_workflow_run(
            db,
            user=user,
            title="cancel-control",
            question="检查客服 FAQ 重复咨询并优化知识库",
        )
        run_id = run.id
        calls = {"count": 0}

        def fake_collaborate(_db, **_kwargs):
            calls["count"] += 1
            with factory() as control:
                set_collaboration_run_status(
                    control,
                    run_id=run_id,
                    action="cancel",
                )
            return CollaborationResult(
                draft=DecisionDraft(
                    evidence=[],
                    options=[],
                    recommendation="取消后返回的结果不应写回",
                    decision_basis="cancel-test",
                    risk_level="low",
                    source="test",
                ),
                run_ids=["run-cancel-test"],
            )

        monkeypatch.setattr(
            collaboration_runs_module,
            "collaborate_on_decision",
            fake_collaborate,
        )
        process_collaboration_run(db, run_id=run_id, worker_id="cancel-worker")
        db.expire_all()
        stored = db.query(CollaborationRun).filter(CollaborationRun.id == run_id).one()
        tasks = (
            db.query(CollaborationTask)
            .filter(CollaborationTask.run_id == run_id)
            .all()
        )
        assert stored.status == "cancelled"
        assert calls["count"] == 1
        assert all(task.status == "cancelled" for task in tasks)
        assert all(not task.output_text for task in tasks)


def test_company_run_controls_pause_resume_retry_and_cancel():
    factory = _factory()
    user_id, _model, _levels = _seed_company(factory)
    with factory() as db:
        user = db.query(User).filter(User.id == user_id).one()
        run = create_company_workflow_run(
            db,
            user=user,
            title="control-actions",
            question="制作财务采购预算模板",
        )
        tasks = (
            db.query(CollaborationTask)
            .filter(CollaborationTask.run_id == run.id)
            .order_by(CollaborationTask.position.asc())
            .all()
        )
        run.status = "running"
        tasks[0].status = "failed"
        tasks[0].attempts = int(tasks[0].max_attempts or 2)
        tasks[0].error_summary = "temporary model timeout"
        db.commit()

        paused = set_collaboration_run_status(db, run_id=run.id, action="pause")
        assert paused.status == "paused"
        resumed = set_collaboration_run_status(db, run_id=run.id, action="resume")
        assert resumed.status == "pending"
        assert resumed.stage == "queued"

        retried = set_collaboration_run_status(db, run_id=run.id, action="retry")
        db.refresh(tasks[0])
        assert retried.status == "pending"
        assert retried.stage == "retry_queued"
        assert tasks[0].status == "ready"
        assert tasks[0].attempts == 0
        assert tasks[0].error_summary is None

        cancelled = set_collaboration_run_status(db, run_id=run.id, action="cancel")
        db.refresh(tasks[0])
        db.refresh(tasks[-1])
        assert cancelled.status == "cancelled"
        assert tasks[0].status == "cancelled"
        assert tasks[-1].status == "cancelled"
        with pytest.raises(CollaborationRunError, match="已取消任务不能重试"):
            set_collaboration_run_status(db, run_id=run.id, action="retry")


def test_collaboration_json_dump_remains_valid_when_budget_is_exceeded():
    payload = {
        "recommendation": "公司四层高管简报。" * 4000,
        "findings": [
            {
                "task": "岗位任务说明。" * 120,
                "recommendation": "岗位结论与审批边界。" * 150,
            }
            for _ in range(44)
        ],
        "conflicts": [
            {"task_id": f"task-{index}", "marker": "冲突", "text": "风险说明。" * 200}
            for index in range(20)
        ],
    }

    encoded = collaboration_runs_module._dump(payload)

    assert len(encoded) <= 64000
    decoded = json.loads(encoded)
    assert decoded["recommendation"]
    assert len(decoded["findings"]) == 44
    assert decoded["findings"][0]["recommendation"]
    assert decoded["conflicts"]


def test_finalize_run_persists_readable_output_for_large_dag():
    factory = _factory()
    user_id, _model, _levels = _seed_company(factory)
    with factory() as db:
        user = db.query(User).filter(User.id == user_id).one()
        run = create_company_workflow_run(
            db,
            user=user,
            title="large-dag-output",
            question="评估 RAG 检索系统上线方案，覆盖算法、接口、容量、合规与验收。",
        )
        tasks = (
            db.query(CollaborationTask)
            .filter(CollaborationTask.run_id == run.id)
            .order_by(CollaborationTask.position.asc())
            .all()
        )
        assert len(tasks) >= 20
        for task in tasks:
            task.status = "succeeded"
            task.output_text = "岗位结论、证据、风险与人工审批边界。" * 300
            task.evidence_json = json.dumps(
                [
                    {
                        "source": f"doc-{task.position}-{index}",
                        "quote": "可核验制度条款与岗位交付标准。" * 4,
                    }
                    for index in range(2)
                ],
                ensure_ascii=False,
            )
        db.commit()

        case = collaboration_runs_module._finalize_run(
            db,
            run=run,
            user=user,
            tasks=tasks,
            run_ids=[],
        )
        stored = json.loads(run.output_json)
        assert len(run.output_json) <= 64000
        assert stored["case_id"] == case.id
        assert stored["finding_count"] == len(tasks)
        assert len(stored["findings"]) == len(tasks)
        assert stored["recommendation"].startswith("公司四层工作流高管简报")
        assert stored["evidence_count"] == len(tasks) * 2

        view = collaboration_runs_module.collaboration_run_to_dict(db, run)
        assert view["output"]["recommendation"].startswith("公司四层工作流高管简报")
        assert len(view["output"]["findings"]) == len(tasks)
        assert view["output"]["evidence_count"] == len(tasks) * 2
