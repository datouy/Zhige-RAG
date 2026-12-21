from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from api.routes import agent as routes
from src.agent_orchestration import _task_for_agent
from src.agent_runs import AgentPolicyError, enforce_agent_request_policy
from src.db.models import AgentDelegation, AgentRun, Base, DecisionCase, KnowledgeBase, SavedAgent, User
from src.decision_auto import DecisionDraft
from src.employee_routing import route_agents
from src.team_chat import is_employee_directory_query, score_employee


def _client():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as db:
        user = User(
            id="team-user",
            username="team-user",
            email="team@example.com",
            role="admin",
            department="algorithm",
            is_admin=True,
            is_active=True,
        )
        db.add(user)
        employees = (
            ("产品经理数字员工", "product-manager", "product", "产品管理知识库"),
            ("算法工程师数字员工", "algorithm-engineer", "algorithm", "算法工程知识库"),
            ("财务风险官数字员工", "finance-risk", "finance", "财务风险知识库"),
        )
        for name, role, department, kb_name in employees:
            kb = KnowledgeBase(
                id=f"kb-{department}",
                user_id=user.id,
                name=kb_name,
                collection_name=f"collection-{department}",
                is_default=False,
            )
            db.add(kb)
            db.add(
                SavedAgent(
                    id=f"agent-{department}",
                    user_id=user.id,
                    kb_id=kb.id,
                    name=name,
                    role_code=role,
                    department=department,
                    instructions=f"负责 {department} 岗位职责与风险审查",
                    status="active",
                    max_steps=5,
                    scope_json='{"decision_types":["business_event"]}',
                )
            )
        db.commit()

    app = FastAPI()
    app.include_router(routes.router)

    def get_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    def current_user():
        with factory() as db:
            return db.query(User).filter(User.id == "team-user").one()

    app.dependency_overrides[routes.get_db] = get_db
    app.dependency_overrides[routes.get_current_user] = current_user
    return TestClient(app), factory


def test_team_chat_management_query_lists_employees_without_runs():
    client, factory = _client()
    with client:
        response = client.post(
            "/api/v1/agent/team/chat",
            json={"query": "我现在有哪些员工"},
        )
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["mode"] == "directory"
        assert data["employee_count"] == 3
        assert {item["role_code"] for item in data["employees"]} == {
            "product-manager",
            "algorithm-engineer",
            "finance-risk",
        }
        assert all("instructions" not in item for item in data["employees"])
        assert all("cost_budget" not in item for item in data["employees"])
        assert data["run_ids"] == []

    with factory() as db:
        assert db.query(AgentRun).count() == 0
        assert db.query(AgentDelegation).count() == 0


def test_team_chat_business_query_keeps_three_attributed_claims(monkeypatch):
    client, factory = _client()
    questions = {}

    monkeypatch.setattr(
        "api.deps.get_runtime_pipeline",
        lambda user_id, kb: SimpleNamespace(answer=lambda *args, **kwargs: None),
    )

    def draft_for_agent(*, agent, question, **kwargs):
        questions[agent.role_code] = question
        return DecisionDraft(
            evidence=[
                {
                    "source": f"{agent.role_code}-policy.md",
                    "quote": f"{agent.name}的岗位依据",
                    "score": 0.9,
                }
            ],
            options=[],
            recommendation=f"{agent.name}已按岗位边界完成认领。",
            decision_basis="测试证据",
            risk_level="high",
            source="test",
        )

    monkeypatch.setattr("src.team_chat.generate_decision_draft", draft_for_agent)

    with client:
        response = client.post(
            "/api/v1/agent/team/chat",
            json={
                "query": "评估推荐模型 V2 下周进入 5% 灰度上线的方案、风险和人工审批",
                "session_id": "session-1",
            },
        )
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["mode"] == "team_chat"
        assert len(data["claims"]) == 3
        assert all(item["status"] == "succeeded" for item in data["claims"])
        assert len(data["run_ids"]) == 3
        assert data["routing"]["confidence"] >= data["routing"]["threshold"]
        assert "algorithm-engineer" in data["routing"]["required_agents"]
        assert "finance-risk" in data["routing"]["optional_agents"]
        assert data["manager"]["completion_status"] == "ready_for_human_review"
        assert data["manager"]["supporting_evidence"]
        assert "人工负责人" in data["answer"]
        assert {item["agent_id"] for item in data["evidence"]} == {
            "agent-product",
            "agent-algorithm",
            "agent-finance",
        }
        assert all(item["kb_id"] and item["kb_name"] for item in data["evidence"])
        assert data["final_owner"] == "team-user"
        chain = data["collaboration_chain"]
        assert len(chain) == 3
        assert chain[0]["from_agent_id"] is None
        assert chain[1]["from_agent_id"] == chain[0]["to_agent_id"]
        assert chain[2]["from_agent_id"] == chain[1]["to_agent_id"]
        assert sum("【前序员工岗位意见】" in value for value in questions.values()) == 2

    with factory() as db:
        assert db.query(AgentRun).count() == 3
        assert db.query(AgentRun).filter(AgentRun.status == "running").count() == 0
        assert db.query(AgentDelegation).count() == 3
        assert db.query(AgentDelegation).filter(AgentDelegation.from_agent_id.is_not(None)).count() == 2
        assert db.query(DecisionCase).count() == 0


def test_rag_tokenization_query_auto_claims_algorithm_engineer(monkeypatch):
    client, factory = _client()

    monkeypatch.setattr(
        "api.deps.get_runtime_pipeline",
        lambda user_id, kb: SimpleNamespace(answer=lambda *args, **kwargs: None),
    )

    def draft_for_agent(*, agent, **kwargs):
        return DecisionDraft(
            evidence=[],
            options=[],
            recommendation=f"{agent.name}已给出 RAG 分词优化建议。",
            decision_basis="测试证据",
            risk_level="medium",
            source="test",
        )

    monkeypatch.setattr("src.team_chat.generate_decision_draft", draft_for_agent)

    with client:
        response = client.post(
            "/api/v1/agent/team/chat",
            json={
                "query": "RAG项目上 你觉得分词上面 有哪些可以进行优化",
                "session_id": "rag-route-test",
            },
        )
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["mode"] == "team_chat"
        assert len(data["claims"]) == 1
        assert data["claims"][0]["role_code"] == "algorithm-engineer"
        assert data["claims"][0]["status"] == "succeeded"
        assert data["collaboration_chain"][0]["from_agent_id"] is None

    with factory() as db:
        assert db.query(AgentRun).count() == 1


def test_employee_claim_scoring_and_directory_intent():
    product = SavedAgent(
        user_id="u",
        kb_id="kb",
        name="产品经理数字员工",
        role_code="product-manager",
        department="product",
        status="active",
    )
    algorithm = SavedAgent(
        user_id="u",
        kb_id="kb",
        name="算法工程师数字员工",
        role_code="algorithm-engineer",
        department="algorithm",
        status="active",
    )

    query = "推荐模型 V2 进入 5% 灰度，需要评估指标、延迟压测和回滚"
    product_score, _ = score_employee(product, query)
    algorithm_score, matches = score_employee(algorithm, query)
    assert algorithm_score > product_score
    assert "模型" in matches
    assert is_employee_directory_query("我现在有哪些员工")
    assert is_employee_directory_query("谁在线，能认领什么")
    assert not is_employee_directory_query("这个模型发布风险怎么评估")
    rag_score, rag_matches = score_employee(
        algorithm, "RAG项目上分词和召回有哪些可以优化"
    )
    assert rag_score > 0
    assert "rag" in rag_matches
    assert "分词" in rag_matches


def test_hybrid_route_recalls_implicit_finance_and_keeps_product_optional():
    agents = [
        SavedAgent(
            id="agent-product",
            user_id="u",
            kb_id="kb-product",
            name="产品经理数字员工",
            role_code="product-manager",
            department="product",
            status="active",
        ),
        SavedAgent(
            id="agent-algorithm",
            user_id="u",
            kb_id="kb-algorithm",
            name="算法工程师数字员工",
            role_code="algorithm-engineer",
            department="algorithm",
            status="active",
        ),
        SavedAgent(
            id="agent-finance",
            user_id="u",
            kb_id="kb-finance",
            name="财务风险官数字员工",
            role_code="finance-risk",
            department="finance",
            status="active",
        ),
    ]

    plan = route_agents(agents, "开发算法并预计支出")

    assert plan.needs_clarification is False
    assert plan.primary_agents == ["agent-algorithm"]
    assert set(plan.required_agents) == {"agent-algorithm", "agent-finance"}
    assert plan.optional_agents == ["agent-product"]
    assert [item.agent.role_code for item in plan.selected] == [
        "algorithm-engineer",
        "finance-risk",
        "product-manager",
    ]


def test_ambiguous_team_query_returns_one_clarification_without_runs():
    client, factory = _client()

    with client:
        response = client.post(
            "/api/v1/agent/team/chat",
            json={"query": "这个怎么优化"},
        )
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["mode"] == "clarification"
        assert data["claims"] == []
        assert data["run_ids"] == []
        assert data["routing"]["needs_clarification"] is True
        assert "请先补充" in data["answer"]

    with factory() as db:
        assert db.query(AgentRun).count() == 0
        assert db.query(AgentDelegation).count() == 0


def test_algorithm_engineer_claim_uses_technical_rollout_task():
    agent = SavedAgent(
        user_id="u",
        kb_id="kb",
        name="算法工程师数字员工",
        role_code="algorithm-engineer",
        department="algorithm",
        status="active",
    )

    task = _task_for_agent(agent, 0)

    assert "算法职责认领" in task
    assert "基线" in task
    assert "P95" in task
    assert "回滚" in task
    assert "列出可引用依据" not in task


def test_team_chat_generic_intake_claims_active_specialists(monkeypatch):
    client, factory = _client()
    specialized_types = {
        "agent-product": ["product_strategy"],
        "agent-algorithm": ["rag_evaluation"],
        "agent-finance": ["budget_review"],
    }
    with factory() as db:
        for agent_id, decision_types in specialized_types.items():
            agent = db.query(SavedAgent).filter(SavedAgent.id == agent_id).one()
            agent.scope_json = json.dumps(
                {
                    "decision_types": decision_types,
                    "source_channels": ["agent_chat"],
                    "allowed_action_modes": ["assisted"],
                }
            )
        db.commit()

    monkeypatch.setattr(
        "api.deps.get_runtime_pipeline",
        lambda user_id, kb: SimpleNamespace(answer=lambda *args, **kwargs: None),
    )

    def draft_for_agent(*, agent, **kwargs):
        return DecisionDraft(
            evidence=[],
            options=[],
            recommendation=f"{agent.name}已认领通用业务问题。",
            decision_basis="测试证据",
            risk_level="medium",
            source="test",
        )

    monkeypatch.setattr("src.team_chat.generate_decision_draft", draft_for_agent)

    with client:
        response = client.post(
            "/api/v1/agent/team/chat",
            json={
                "query": "请评估 RAG 产品上线方案、预算和人工审批",
                "session_id": "specialized-company-team",
            },
        )
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["mode"] == "team_chat"
        assert data["routing"]["excluded"] == []
        assert "agent-algorithm" in data["routing"]["required_agent_ids"]
        assert all(item["status"] == "succeeded" for item in data["claims"])


def test_explicit_task_type_still_enforces_employee_scope():
    agent = SavedAgent(
        user_id="u",
        kb_id="kb",
        name="算法工程师数字员工",
        role_code="algorithm-engineer",
        department="algorithm",
        status="active",
        scope_json=json.dumps(
            {
                "decision_types": ["rag_evaluation"],
                "source_channels": ["agent_chat"],
                "allowed_action_modes": ["assisted"],
            }
        ),
    )

    plan = route_agents(
        [agent],
        "优化 RAG 分词与召回",
        decision_type="contract_exception",
        allow_generic_intake=True,
    )
    assert plan.selected == []
    assert plan.excluded[0].exclusion == "岗位范围不包含任务类型 contract_exception"

    with pytest.raises(AgentPolicyError, match="任务类型"):
        enforce_agent_request_policy(
            agent,
            decision_type="contract_exception",
            action_mode="assisted",
            source_channel="agent_chat",
            allow_generic_intake=True,
        )
