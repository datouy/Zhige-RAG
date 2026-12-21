from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.agent_runs import (
    AgentPolicyError,
    _period_start,
    agent_run_metrics,
    enforce_agent_budget,
    enforce_agent_request_policy,
    fail_running_runs_for_trigger,
    finish_agent_run,
    link_agent_runs_to_case,
    start_agent_run,
)
from src.agent_orchestration import _task_for_agent, collaborate_on_decision
from src.db.models import (
    Base,
    AgentRun,
    CostLedger,
    DecisionEvent,
    DecisionShare,
    KnowledgeBase,
    KnowledgeBaseMember,
    OrganizationLearning,
    SavedAgent,
    User,
    WorkflowTask,
)
from src.decision_auto import create_decision_from_event, generate_decision_draft
from src.decision_cases import (
    DecisionCaseError,
    create_decision_case,
    decision_case_events,
    resubmit_decision_case,
    review_decision_case,
    update_decision_case,
    visible_decision_cases,
)
from src.decision_execution import compensate_decision_case, execute_decision_case
from src.decision_sla import scan_decision_slas_once
from src.organization_memory import capture_decision_learning
from src.utils import utcnow
from src.workflow_engine import enqueue_task, process_due_tasks, register_handler


@pytest.fixture()
def db_session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    try:
        yield session
    finally:
        session.close()


def _user(user_id: str, *, role: str = "editor", department: str = "") -> User:
    return User(
        id=user_id,
        username=user_id,
        email=f"{user_id}@example.com",
        role=role,
        department=department,
        is_admin=role == "admin",
        is_active=True,
    )


def test_multi_level_approval_sod_request_changes_and_event_ledger(db_session, monkeypatch):
    monkeypatch.setenv("ZHIGE_AUTH_MODE", "team")
    owner = _user("owner", department="ops")
    reviewer = _user("reviewer", department="risk")
    admin = _user("admin", role="admin", department="risk")
    db_session.add_all([owner, reviewer, admin])
    db_session.commit()
    row = create_decision_case(
        db_session,
        created_by=owner.id,
        title="生产迁移窗口",
        decision_type="production_change",
        question="是否在高峰期前执行数据库迁移？",
        risk_level="high",
        action_mode="blocked",
        amount=120000,
        approval_chain=[
            {"required_role": "editor", "label": "业务复核"},
            {"required_role": "admin", "label": "管理员终审"},
        ],
    )
    assert row.status == "pending_review"
    chain = json.loads(row.approval_chain_json)
    assert len(chain) >= 2
    assert chain[-1]["required_role"] == "admin"

    with pytest.raises(DecisionCaseError, match="职责分离"):
        review_decision_case(
            db_session, row=row, reviewer=owner, action="approve"
        )
    row = review_decision_case(
        db_session,
        row=row,
        reviewer=reviewer,
        action="request_changes",
        note="缺少回滚预案",
    )
    assert row.status == "changes_requested"
    row = update_decision_case(
        db_session,
        row=row,
        actor=owner,
        changes={"evidence": [{"source": "变更制度", "quote": "必须有回滚预案"}]},
        note="补充回滚预案",
    )
    row = resubmit_decision_case(db_session, row=row, actor=owner, note="已补充")
    row = review_decision_case(
        db_session, row=row, reviewer=reviewer, action="approve", note="风险复核通过"
    )
    assert row.status == "pending_review"
    row = review_decision_case(
        db_session, row=row, reviewer=admin, action="approve", note="管理员终审通过"
    )
    assert row.status == "approved"

    events = decision_case_events(db_session, row.id)
    assert [item["sequence"] for item in events] == list(range(1, len(events) + 1))
    assert any(item["event_type"] == "approval.request_changes" for item in events)
    assert any(item["event_type"] == "case.resubmitted" for item in events)
    assert any(item["event_type"] == "approval.approve" for item in events)


def test_visibility_by_kb_department_and_explicit_share(db_session, monkeypatch):
    monkeypatch.setenv("ZHIGE_AUTH_MODE", "team")
    owner = _user("owner", department="sales")
    kb_viewer = _user("kbviewer", role="viewer", department="legal")
    teammate = _user("teammate", role="viewer", department="sales")
    outsider = _user("outsider", role="viewer", department="support")
    db_session.add_all([owner, kb_viewer, teammate, outsider])
    kb = KnowledgeBase(
        user_id=owner.id,
        name="合同库",
        collection_name="contracts",
        is_default=False,
    )
    db_session.add(kb)
    db_session.flush()
    db_session.add(
        KnowledgeBaseMember(kb_id=kb.id, user_id=kb_viewer.id, role="viewer")
    )
    db_session.commit()

    kb_case = create_decision_case(
        db_session,
        created_by=owner.id,
        title="合同例外",
        decision_type="contract_exception",
        question="是否接受例外条款？",
        kb_id=kb.id,
        visibility="knowledge_base",
        department="sales",
    )
    dept_case = create_decision_case(
        db_session,
        created_by=owner.id,
        title="部门折扣",
        decision_type="discount",
        question="是否批准部门折扣？",
        visibility="department",
        department="sales",
    )
    shared_case = create_decision_case(
        db_session,
        created_by=owner.id,
        title="共享案例",
        decision_type="exception",
        question="是否共享？",
        visibility="private",
        department="sales",
    )
    db_session.add(
        DecisionShare(
            case_id=shared_case.id,
            subject_type="user",
            subject_id=outsider.id,
            access="viewer",
            created_by=owner.id,
        )
    )
    db_session.commit()

    assert {row.id for row in visible_decision_cases(db_session, kb_viewer).all()} == {kb_case.id}
    assert {row.id for row in visible_decision_cases(db_session, teammate).all()} == {
        dept_case.id
    }
    assert {row.id for row in visible_decision_cases(db_session, outsider).all()} == {
        shared_case.id
    }


def test_rag_intake_creates_grounded_case(db_session):
    user = _user("owner", department="procurement")
    db_session.add(user)
    db_session.commit()

    class Pipeline:
        def answer(self, *args, **kwargs):
            return SimpleNamespace(
                answer="建议补充担保条款后批准，并执行管理员审批。",
                sources=[
                    {
                        "source": "采购制度.md",
                        "cite": "采购制度.md#第3条",
                        "snippet": "预付款原则上不超过30%。",
                        "score": 0.91,
                    }
                ],
            )

    row = create_decision_from_event(
        db_session,
        user=user,
        pipeline=Pipeline(),
        body={
            "source_event_id": "evt-001",
            "title": "供应商预付款例外",
            "decision_type": "contract_exception",
            "question": "是否把预付款从30%提高到50%？",
            "event_summary": "供应商要求提高预付款",
            "amount": 120000,
            "action_mode": "assisted",
            "source_channel": "test",
        },
    )
    assert row.auto_generated is True
    assert row.risk_level == "high"
    assert "采购制度" in row.evidence_json
    assert "担保" in row.recommendation
    assert db_session.query(DecisionEvent).filter_by(case_id=row.id).count() == 1

    duplicate = create_decision_from_event(
        db_session,
        user=user,
        pipeline=Pipeline(),
        body={
            "source_event_id": "evt-001",
            "title": "重复事件",
            "decision_type": "other",
            "question": "重复？",
        },
    )
    assert duplicate.id == row.id


def test_agent_scope_blocks_out_of_job_requests(db_session):
    user = _user("owner", department="algorithm")
    agent = SavedAgent(
        user_id=user.id,
        kb_id="kb-1",
        name="算法工程师",
        max_steps=5,
        scope_json=json.dumps(
            {
                "decision_types": ["algorithm_code_review"],
                "source_channels": ["event_api"],
                "allowed_action_modes": ["assisted"],
                "max_amount": 1000,
            }
        ),
    )
    with pytest.raises(AgentPolicyError, match="任务类型"):
        enforce_agent_request_policy(
            agent,
            decision_type="contract_payment",
            amount=100,
            action_mode="assisted",
            source_channel="event_api",
        )
    with pytest.raises(AgentPolicyError, match="金额"):
        enforce_agent_request_policy(
            agent,
            decision_type="algorithm_code_review",
            amount=5000,
            action_mode="assisted",
            source_channel="event_api",
        )


def test_daily_budget_period_uses_company_timezone(monkeypatch):
    monkeypatch.setenv("ZHIGE_TIMEZONE", "Asia/Shanghai")
    from datetime import datetime

    utc_now = datetime(2026, 12, 13, 17, 30)
    assert _period_start("daily", utc_now) == datetime(2026, 12, 13, 16, 0)


def test_agent_intake_writes_run_sla_and_escalation_snapshot(db_session):
    user = _user("owner", department="algorithm")
    agent = SavedAgent(
        user_id=user.id,
        kb_id="kb-1",
        name="算法工程师",
        role_code="algorithm-engineer",
        department="algorithm",
        instructions="评估模型方案",
        max_steps=5,
        scope_json=json.dumps(
            {
                "decision_types": ["model_evaluation"],
                "source_channels": ["event_api"],
                "allowed_action_modes": ["assisted"],
            }
        ),
        sla_json=json.dumps({"hours_by_risk": {"high": 3}}),
        escalation_json=json.dumps(
            [{"level": 1, "department": "algorithm", "label": "算法负责人复核"}]
        ),
    )
    db_session.add_all([user, agent])
    db_session.commit()

    prompts = []

    class Pipeline:
        def answer(self, *args, **kwargs):
            prompts.append(args[0])
            return SimpleNamespace(
                answer="建议先建立强基线并固定评测切分。",
                sources=[{"source": "模型评测规范.md", "snippet": "必须防止数据泄漏。"}],
            )

    before = utcnow()
    row = create_decision_from_event(
        db_session,
        user=user,
        pipeline=Pipeline(),
        body={
            "source_event_id": "algo-evt-1",
            "agent_id": agent.id,
            "title": "模型评测方案",
            "decision_type": "model_evaluation",
            "question": "新模型能否进入灰度？",
            "event_summary": "离线指标提升",
            "risk_level": "high",
            "action_mode": "assisted",
            "source_channel": "event_api",
        },
    )
    assert row.status == "pending_review"
    assert "评估模型方案" in prompts[0]
    assert row.sla_due_at is not None
    assert 2 <= (row.sla_due_at - before).total_seconds() / 3600 <= 3.1
    assert json.loads(row.sla_snapshot_json)["hours"] == 3
    assert json.loads(row.escalation_snapshot_json)[0]["department"] == "algorithm"

    run = db_session.query(AgentRun).filter_by(agent_id=agent.id).one()
    assert run.case_id == row.id
    assert run.status == "succeeded"
    assert "模型评测规范" in run.evidence_json
    ledger = db_session.query(CostLedger).filter_by(run_id=run.id).one()
    assert ledger.case_id == row.id
    assert ledger.kind == "decision_intake"


def test_multi_agent_collaboration_records_delegations_and_conflicts(db_session):
    user = _user("owner", department="sales")
    risk_agent = SavedAgent(
        user_id=user.id,
        kb_id="kb-1",
        name="风险员工",
        role_code="risk-reviewer",
        instructions="检查风险和交付约束",
        max_steps=5,
        department="risk",
    )
    ops_agent = SavedAgent(
        user_id=user.id,
        kb_id="kb-1",
        name="运营员工",
        role_code="operations",
        instructions="检查产能和执行路径",
        max_steps=5,
        department="ops",
    )
    db_session.add_all([user, risk_agent, ops_agent])
    db_session.commit()

    class Pipeline:
        def answer(self, *args, **kwargs):
            return SimpleNamespace(
                answer="风险过高，建议拒绝自动承诺，必须转人工确认产能。",
                sources=[{"source": "产能制度.md", "snippet": "交付前必须确认产能。"}],
            )

    result = collaborate_on_decision(
        db_session,
        user=user,
        question="是否向客户承诺两周交付？",
        event_summary="销售要求确认交付日期",
        decision_type="delivery_commitment",
        explicit_agent_ids=[risk_agent.id, ops_agent.id],
        pipeline=Pipeline(),
    )
    assert len(result.delegations) == 2
    assert all(item.status == "succeeded" for item in result.delegations)
    assert len(result.run_ids) == 2
    assert all(item.run_id for item in result.delegations)
    assert db_session.query(AgentRun).filter(AgentRun.id.in_(result.run_ids)).count() == 2
    assert db_session.query(CostLedger).filter(CostLedger.run_id.in_(result.run_ids)).count() == 2
    case = create_decision_case(
        db_session,
        created_by=user.id,
        title="跨团队交付评估",
        decision_type="delivery_commitment",
        question="是否承诺两周交付？",
        risk_level="high",
        action_mode="assisted",
    )
    assert link_agent_runs_to_case(
        db_session,
        run_ids=result.run_ids,
        case_id=case.id,
    ) == 2
    assert all(
        row.case_id == case.id
        for row in db_session.query(AgentRun).filter(AgentRun.id.in_(result.run_ids)).all()
    )
    assert all(
        row.case_id == case.id
        for row in db_session.query(CostLedger)
        .filter(CostLedger.run_id.in_(result.run_ids))
        .all()
    )
    assert result.conflicts
    assert result.draft.risk_level == "high"
    assert "协作意见" in result.draft.recommendation


def test_finance_risk_employee_receives_finance_specific_task():
    agent = SavedAgent(
        user_id="owner",
        kb_id="kb-finance",
        name="财务风险官",
        role_code="finance-risk",
        instructions="审核预算、合同、付款和成本风险",
        max_steps=5,
        department="finance",
    )

    task = _task_for_agent(agent, 2)

    assert task.startswith("【财务风险职责认领】")
    assert "预算上限" in task
    assert "供应商合同" in task
    assert "转人工复核" in task


def test_employee_fallback_replaces_insufficient_answer_with_grounded_evidence():
    user = _user("owner", department="algorithm")
    agent = SavedAgent(
        user_id=user.id,
        kb_id="kb-algorithm",
        name="算法工程师数字员工",
        role_code="algorithm-engineer",
        instructions="审核模型灰度门禁",
        max_steps=5,
        department="algorithm",
    )

    class Pipeline:
        def answer(self, *args, **kwargs):
            return SimpleNamespace(
                answer="抱歉，知识库中未找到相关信息，无法回答该问题。",
                sources=[
                    {
                        "source": "algorithm-gates.md",
                        "snippet": "进入 5% 灰度前必须完成容量压测和回滚演练。",
                        "score": 0.9,
                    }
                ],
                raw_hits=[],
                verification={},
            )

    draft = generate_decision_draft(
        user=user,
        question="缺少压测和回滚演练，能否进入灰度？",
        agent=agent,
        pipeline=Pipeline(),
    )

    assert "已从本岗位知识库检索到 1 条可核验依据" in draft.recommendation
    assert "容量压测和回滚演练" in draft.recommendation
    assert "[1]" in draft.recommendation
    assert "未找到相关信息" not in draft.recommendation


def test_employee_retries_with_focused_prompt_when_initial_answer_is_insufficient():
    user = _user("owner", department="algorithm")
    agent = SavedAgent(
        user_id=user.id,
        kb_id="kb-algorithm",
        name="算法工程师数字员工",
        role_code="algorithm-engineer",
        instructions="审核模型灰度门禁",
        max_steps=5,
        department="algorithm",
    )
    prompts = []

    class Pipeline:
        def answer(self, question, *args, **kwargs):
            prompts.append(question)
            source = {
                "source": "algorithm-gates.md",
                "snippet": "进入 5% 灰度前必须完成容量压测和回滚演练。",
                "score": 0.9,
            }
            if len(prompts) == 1:
                return SimpleNamespace(
                    answer="抱歉，根据当前知识库我没有找到相关信息。",
                    sources=[source],
                    raw_hits=[],
                    verification={},
                )
            return SimpleNamespace(
                answer="岗位聚焦结论：容量压测和回滚演练尚未完成，不能进入灰度 [1]。",
                sources=[source],
                raw_hits=[],
                verification={},
            )

    draft = generate_decision_draft(
        user=user,
        question="缺少压测和回滚演练，能否进入灰度？",
        agent=agent,
        pipeline=Pipeline(),
    )

    assert len(prompts) == 2
    assert prompts[1].startswith("算法工程师数字员工职责评审：")
    assert draft.recommendation == "岗位聚焦结论：容量压测和回滚演练尚未完成，不能进入灰度 [1]。"


def test_employee_keeps_substantive_answer_that_mentions_an_unanswerable_input():
    user = _user("owner", department="algorithm")
    agent = SavedAgent(
        user_id=user.id,
        kb_id="kb-algorithm",
        name="算法工程师数字员工",
        role_code="algorithm-engineer",
        instructions="审核模型灰度门禁",
        max_steps=5,
        department="algorithm",
    )
    long_answer = (
        "岗位聚焦结论：现有知识库无法回答该问题的全部业务数据，因此本岗位先给出可执行的灰度门禁框架。"
        "进入灰度前必须补齐容量压测、回滚演练和权限复核证据，由研发经理逐项验收；"
        "未通过项须逐条返工并保留修改前后差异。任何生产发布、安全例外和真实系统写入都必须转人工审批。"
        "对于缺失指标，应登记为未验证项，不得写成已验证事实，也不得用假设替代审批。"
        "通过条件包括证据来源可追溯、责任人明确、回滚步骤经过演练、监控阈值获运营确认，并形成人工审批记录。"
        "若两轮返工仍未达标，按残余风险升级至技术总监与人工负责人，不在本岗位伪报完成。"
        "以上框架仅依据本岗位职责与交付规则 [1]，具体数值待业务方补证后确认。"
    )
    assert len(long_answer) > 240

    class Pipeline:
        def answer(self, *args, **kwargs):
            return SimpleNamespace(
                answer=long_answer,
                sources=[
                    {
                        "source": "algorithm-gates.md",
                        "snippet": "进入灰度前必须完成容量压测、回滚演练和人工审批。",
                        "score": 0.9,
                    }
                ],
                raw_hits=[],
                verification={},
            )

    draft = generate_decision_draft(
        user=user,
        question="缺少压测数据，能否进入灰度？",
        agent=agent,
        pipeline=Pipeline(),
    )

    assert draft.recommendation == long_answer
    assert "系统未返回可通过安全校验的生成式结论" not in draft.recommendation


def test_employee_retries_when_initial_answer_is_empty():
    user = _user("owner", department="algorithm")
    agent = SavedAgent(
        user_id=user.id,
        kb_id="kb-algorithm",
        name="算法工程师数字员工",
        role_code="algorithm-engineer",
        instructions="审核模型灰度门禁",
        max_steps=5,
        department="algorithm",
    )
    prompts = []

    class Pipeline:
        def answer(self, question, *args, **kwargs):
            prompts.append(question)
            source = {
                "source": "algorithm-gates.md",
                "snippet": "进入灰度前必须完成容量压测和回滚演练。",
                "score": 0.9,
            }
            if len(prompts) == 1:
                return SimpleNamespace(
                    answer="",
                    sources=[source],
                    raw_hits=[],
                    verification={"refused": False},
                )
            return SimpleNamespace(
                answer="岗位聚焦结论：容量压测和回滚演练尚未完成，不能进入灰度 [1]。",
                sources=[source],
                raw_hits=[],
                verification={},
            )

    draft = generate_decision_draft(
        user=user,
        question="缺少压测和回滚演练，能否进入灰度？",
        agent=agent,
        pipeline=Pipeline(),
    )

    assert len(prompts) == 2
    assert draft.recommendation == "岗位聚焦结论：容量压测和回滚演练尚未完成，不能进入灰度 [1]。"


def test_execution_idempotency_receipt_and_compensation(db_session, monkeypatch):
    user = _user("owner", role="admin")
    db_session.add(user)
    db_session.commit()
    row = create_decision_case(
        db_session,
        created_by=user.id,
        title="自动续约",
        decision_type="renewal",
        question="是否提交续约订单？",
        risk_level="low",
        action_mode="auto",
        requires_approval=False,
        execution_payload={"order_id": "A-100"},
    )
    monkeypatch.setattr(
        "src.decision_execution._config",
        lambda: {
            "default_adapter": "crm",
            "adapters": {
                "crm": {
                    "url": "https://crm.example/api/actions",
                    "method": "POST",
                    "compensation_url": "https://crm.example/api/compensate",
                }
            },
        },
    )
    calls = []

    class Response:
        status_code = 200
        text = '{"receipt":"R-1"}'

        def json(self):
            return {"receipt": "R-1"}

    def transport(method, url, **kwargs):
        calls.append((method, url, kwargs))
        return Response()

    row = execute_decision_case(db_session, row=row, actor_id=user.id, transport=transport)
    assert row.execution_status == "succeeded"
    assert row.execution_attempts == 1
    assert calls[0][2]["headers"]["Idempotency-Key"] == row.execution_idempotency_key
    assert "R-1" in row.execution_receipt_json

    row = compensate_decision_case(
        db_session, row=row, actor_id=user.id, reason="客户取消", transport=transport
    )
    assert row.compensated_at is not None
    assert calls[-1][1].endswith("/compensate")


def test_agent_budget_blocks_run_after_monthly_limit(db_session):
    user = _user("owner")
    agent = SavedAgent(
        user_id=user.id,
        kb_id="kb-1",
        name="采购员工",
        instructions="按制度处理采购例外",
        max_steps=5,
        cost_budget_json='{"monthly":{"token_limit":100},"max_cost_per_run":1.5}',
    )
    db_session.add_all([user, agent])
    db_session.commit()
    db_session.add(
        CostLedger(
            agent_id=agent.id,
            user_id=user.id,
            kind="agent_run",
            total_tokens=100,
            cost_amount=0.2,
            created_at=utcnow(),
        )
    )
    db_session.commit()
    with pytest.raises(AgentPolicyError, match="预算"):
        enforce_agent_budget(db_session, agent, user)


def test_agent_run_records_tools_tokens_cost_and_metrics(db_session):
    user = _user("owner", department="procurement")
    agent = SavedAgent(
        user_id=user.id,
        kb_id="kb-1",
        name="采购员工",
        instructions="处理采购问题",
        max_steps=5,
        department="procurement",
        cost_budget_json='{"input_cost_per_1k":0.2,"output_cost_per_1k":0.8,"daily":{"token_limit":10000}}',
    )
    db_session.add_all([user, agent])
    db_session.commit()
    run = start_agent_run(
        db_session,
        user=user,
        agent=agent,
        kb_id="kb-1",
        input_text="查询采购制度并给出建议",
    )
    run = finish_agent_run(
        db_session,
        run=run,
        events=[
            {"event": "llm", "data": {"step": 1, "latency_ms": 120.5}},
            {"event": "action", "data": {"tool": "search_documents"}},
            {"event": "observation", "data": {"latency_ms": 12.5, "ok": True}},
            {"event": "done", "data": {"answer": "建议补充三家比价。"}},
        ],
        answer="建议补充三家比价。",
        status="succeeded",
        model_name="test-model",
    )
    assert run.status == "succeeded"
    assert "search_documents" in run.tool_calls_json
    timings = json.loads(run.timings_json)
    assert timings["llm_total_ms"] == 120.5
    assert timings["tool_total_ms"] == 12.5
    assert timings["total_ms"] >= 0
    usage = json.loads(run.token_usage_json)
    assert usage["total_tokens"] > 0
    assert run.cost_amount > 0
    metrics = agent_run_metrics(db_session, agent_id=agent.id, user_id=user.id)
    assert metrics["runs"] == 1
    assert metrics["success_rate"] == 1.0
    assert metrics["total_cost"] > 0


def test_failed_event_intake_can_reconcile_open_agent_runs(db_session):
    user = _user("owner")
    agent = SavedAgent(
        user_id=user.id,
        kb_id="kb-1",
        name="算法员工",
        max_steps=5,
    )
    db_session.add_all([user, agent])
    db_session.commit()
    run = start_agent_run(
        db_session,
        user=user,
        agent=agent,
        kb_id="kb-1",
        input_text="模型评测",
        trigger_type="decision_intake",
        trigger_ref="failed-event-1",
    )
    assert run.status == "running"
    assert fail_running_runs_for_trigger(
        db_session,
        trigger_type="decision_intake",
        trigger_ref="failed-event-1",
        error_code="decision_intake_failed",
        error_summary="模拟下游事务失败",
    ) == 1
    db_session.refresh(run)
    assert run.status == "failed"
    assert run.error_code == "decision_intake_failed"


def test_agent_run_ledgers_remain_valid_json_when_tool_output_is_large(db_session):
    user = _user("owner")
    agent = SavedAgent(user_id=user.id, kb_id="kb-1", name="算法员工", max_steps=5)
    db_session.add_all([user, agent])
    db_session.commit()
    run = start_agent_run(
        db_session,
        user=user,
        agent=agent,
        kb_id="kb-1",
        input_text="检查大型输出",
    )
    run = finish_agent_run(
        db_session,
        run=run,
        events=[
            {
                "event": "observation",
                "data": {"latency_ms": 1, "result": "x" * 100_000},
            }
        ],
        answer="完成",
    )
    tool_calls = json.loads(run.tool_calls_json)
    assert isinstance(tool_calls, list)
    assert tool_calls[0]["data"]["result"].endswith("[truncated]")


def test_outcome_creates_retrospective_eval_and_knowledge_gap(db_session):
    user = _user("owner")
    db_session.add(user)
    db_session.commit()
    row = create_decision_case(
        db_session,
        created_by=user.id,
        title="返修时限例外",
        decision_type="after_sales",
        question="是否延长返修时限？",
        risk_level="medium",
        action_mode="manual",
        requires_approval=False,
    )
    row.outcome_status = "inconclusive"
    row.outcome_summary = "缺少制度依据，未执行"
    row.executed_at = utcnow()
    db_session.commit()
    result = capture_decision_learning(db_session, row=row)
    assert result["created"] >= 3
    kinds = {
        item.kind
        for item in db_session.query(OrganizationLearning).filter_by(case_id=row.id).all()
    }
    assert kinds == {"retrospective", "eval_sample", "rule_revision"}


def test_workflow_queue_is_durable_idempotent_and_retryable(db_session, monkeypatch):
    engine = db_session.get_bind()
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr("src.workflow_engine.SessionLocal", factory)
    seen = []

    def handler(session, payload, worker_id):
        seen.append((payload["value"], worker_id))
        return {"ok": True}

    register_handler("test.noop", handler)
    first = enqueue_task(
        db_session,
        task_type="test.noop",
        payload={"value": 7},
        dedupe_key="test:noop:7",
    )
    second = enqueue_task(
        db_session,
        task_type="test.noop",
        payload={"value": 8},
        dedupe_key="test:noop:7",
    )
    assert first.id == second.id
    assert process_due_tasks(limit=5, worker_id="test-worker") == 1
    db_session.expire_all()
    task = db_session.query(WorkflowTask).filter_by(id=first.id).one()
    assert task.status == "completed"
    assert seen[0][0] == 7


def test_sla_scan_escalates_idempotently_and_can_auto_close(db_session, monkeypatch):
    admin = _user("admin", role="admin")
    db_session.add(admin)
    db_session.commit()
    row = create_decision_case(
        db_session,
        created_by=admin.id,
        title="逾期采购决策",
        decision_type="purchase",
        question="是否批准紧急采购？",
        risk_level="medium",
        action_mode="auto",
        requires_approval=False,
        sla_due_at=utcnow() - timedelta(hours=2),
    )
    engine = db_session.get_bind()
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr("src.decision_sla.SessionLocal", factory)
    cfg = {
        "enabled": True,
        "reminder_minutes": 60,
        "escalation_minutes": 60,
        "max_escalation_level": 3,
        "manual_after_level": 1,
        "auto_close_after_hours": 0,
    }
    first = scan_decision_slas_once(cfg=cfg, now=utcnow())
    second = scan_decision_slas_once(cfg=cfg, now=utcnow())
    assert first["escalated"] == 1
    assert second["escalated"] == 0
    db_session.expire_all()
    escalated = db_session.query(type(row)).filter_by(id=row.id).one()
    assert escalated.sla_escalation_level >= 2
    assert escalated.action_mode == "manual"
    assert escalated.assigned_to == admin.id

    closed = scan_decision_slas_once(
        cfg={**cfg, "auto_close_after_hours": 1}, now=utcnow()
    )
    assert closed["auto_closed"] == 1
    db_session.expire_all()
    row = db_session.query(type(row)).filter_by(id=row.id).one()
    assert row.outcome_status == "inconclusive"


def test_sla_scan_uses_snapshotted_department_target(db_session, monkeypatch):
    creator = _user("creator", role="admin")
    algorithm_owner = _user("algorithm-owner", department="algorithm")
    db_session.add_all([creator, algorithm_owner])
    db_session.commit()
    row = create_decision_case(
        db_session,
        created_by=creator.id,
        title="算法线上事故",
        decision_type="model_incident_analysis",
        question="是否回滚模型？",
        risk_level="high",
        action_mode="auto",
        requires_approval=False,
        sla_due_at=utcnow() - timedelta(hours=2),
    )
    row.escalation_snapshot_json = json.dumps(
        [{"level": 1, "department": "algorithm", "required_role": "editor"}]
    )
    db_session.commit()
    engine = db_session.get_bind()
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr("src.decision_sla.SessionLocal", factory)

    result = scan_decision_slas_once(
        cfg={
            "enabled": True,
            "reminder_minutes": 60,
            "escalation_minutes": 60,
            "max_escalation_level": 3,
            "manual_after_level": 1,
            "auto_close_after_hours": 0,
        },
        now=utcnow(),
    )
    assert result["escalated"] == 1
    db_session.expire_all()
    escalated = db_session.query(type(row)).filter_by(id=row.id).one()
    assert escalated.assigned_to == algorithm_owner.id
    event = (
        db_session.query(DecisionEvent)
        .filter_by(case_id=row.id, event_type="sla.escalated")
        .one()
    )
    payload = json.loads(event.payload_json)
    assert payload["escalation_target"]["department"] == "algorithm"

