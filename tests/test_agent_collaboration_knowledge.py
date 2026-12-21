from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src import agent_orchestration
from src.agent_orchestration import build_work_plan, collaborate_on_decision
from src.db.models import Base, KnowledgeBase, SavedAgent, User
from src.decision_auto import DecisionDraft, generate_decision_draft


def _db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)()


def test_collaboration_uses_each_employees_own_knowledge_and_claim(monkeypatch):
    db = _db()
    user = User(
        id="owner",
        username="owner",
        email="owner@example.com",
        role="admin",
        department="operations",
        is_admin=True,
        is_active=True,
    )
    product_kb = KnowledgeBase(
        id="kb-product",
        user_id=user.id,
        name="产品知识库",
        collection_name="product",
    )
    engineering_kb = KnowledgeBase(
        id="kb-engineering",
        user_id=user.id,
        name="技术知识库",
        collection_name="engineering",
    )
    quality_kb = KnowledgeBase(
        id="kb-quality",
        user_id=user.id,
        name="质量知识库",
        collection_name="quality",
    )
    scope = json.dumps(
        {
            "decision_types": ["business_event"],
            "source_channels": ["decision_collaboration"],
            "allowed_action_modes": ["assisted"],
        }
    )
    agents = [
        SavedAgent(
            id="agent-product",
            user_id=user.id,
            kb_id=product_kb.id,
            name="产品负责人",
            role_code="product-owner",
            department="product",
            instructions="负责产品目标、验收标准与发布策略。",
            scope_json=scope,
            status="active",
        ),
        SavedAgent(
            id="agent-tech",
            user_id=user.id,
            kb_id=engineering_kb.id,
            name="技术架构师",
            role_code="solution-architect",
            department="engineering",
            instructions="把产品目标转成技术方案，负责容量、架构、监控与回滚方案。",
            scope_json=scope,
            status="active",
        ),
        SavedAgent(
            id="agent-quality",
            user_id=user.id,
            kb_id=quality_kb.id,
            name="质量风险官",
            role_code="quality-risk-officer",
            department="quality",
            instructions="负责发布门禁、证据验证与风险判定。",
            scope_json=scope,
            status="active",
        ),
    ]
    db.add_all([user, product_kb, engineering_kb, quality_kb, *agents])
    db.commit()

    plan = build_work_plan(
        db,
        user,
        explicit_agent_ids=[agents[2].id, agents[0].id, agents[1].id],
    )
    assert [item.agent.id for item in plan] == [
        "agent-quality",
        "agent-product",
        "agent-tech",
    ]
    with pytest.raises(ValueError, match="最多可委派 3 个协作数字员工"):
        build_work_plan(
            db,
            user,
            explicit_agent_ids=[item.id for item in agents] + ["agent-extra"],
        )

    calls = []

    def fake_draft(**kwargs):
        calls.append(
            {
                "agent_id": kwargs["agent"].id,
                "kb_id": kwargs["kb"].id,
                "question": kwargs["question"],
            }
        )
        return DecisionDraft(
            evidence=[{"source": f"{kwargs['agent'].name}标准.md", "quote": "岗位门槛"}],
            options=[],
            recommendation="按本岗位标准认领并完成。",
            decision_basis="岗位知识库",
            risk_level="high",
            source="test",
        )

    monkeypatch.setattr(agent_orchestration, "generate_decision_draft", fake_draft)
    result = collaborate_on_decision(
        db,
        user=user,
        question="是否全量发布？",
        event_summary="容量与回滚证据不完整",
        decision_type="business_event",
        action_mode="assisted",
        source_channel="decision_collaboration",
        explicit_agent_ids=[item.id for item in agents],
    )

    assert len(result.delegations) == 3
    assert {call["kb_id"] for call in calls} == {
        "kb-product",
        "kb-engineering",
        "kb-quality",
    }
    assert len(calls) == 3
    tasks = {item.to_agent_id: item.task for item in result.delegations}
    assert "产品职责认领" in tasks["agent-product"]
    assert "技术职责认领" in tasks["agent-tech"]
    assert "质量职责认领" in tasks["agent-quality"]
    assert "专门完成" in calls[0]["question"]
    db.close()


def test_safety_replacement_keeps_retrieved_evidence():
    user = User(
        id="owner",
        username="owner",
        email="owner@example.com",
        role="admin",
        department="",
        is_admin=True,
        is_active=True,
    )

    class Pipeline:
        def answer(self, *args, **kwargs):
            return {
                "answer": "知识库中未找到足够依据。",
                "sources": [],
                "raw_hits": [
                    SimpleNamespace(
                        text="容量压测、权限审计和回滚演练通过后才能全量发布。",
                        score=0.91,
                        metadata={"source": "发布门禁.md"},
                    )
                ],
                "verification": {
                    "status": "unverified",
                    "replacement": {"reason": "hard_verification_defect"},
                },
            }

    draft = generate_decision_draft(
        user=user,
        question="是否全量发布？",
        pipeline=Pipeline(),
    )
    assert len(draft.evidence) == 1
    assert draft.evidence[0]["source"] == "发布门禁.md"
    assert draft.evidence[0]["answer_replaced_by_safety_gate"] is True
    assert "已安全替换" in draft.decision_basis


def test_failed_safety_retry_does_not_discard_first_retrieval():
    user = User(
        id="owner",
        username="owner",
        email="owner@example.com",
        role="admin",
        department="",
        is_admin=True,
        is_active=True,
    )

    class Pipeline:
        def __init__(self):
            self.calls = 0

        def answer(self, *args, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return {
                    "answer": "未通过校验的答案 [9]",
                    "sources": [
                        {
                            "source": "发布门禁.md",
                            "snippet": "容量压测、权限审计和回滚演练通过后才能全量发布。",
                            "score": 0.92,
                        }
                    ],
                    "raw_hits": [],
                    "verification": {
                        "status": "unverified",
                        "replacement": {"reason": "hard_verification_defect"},
                    },
                }
            return {
                "answer": "",
                "sources": [],
                "raw_hits": [],
                "verification": {},
            }

    draft = generate_decision_draft(
        user=user,
        question="是否全量发布？",
        pipeline=Pipeline(),
    )

    assert len(draft.evidence) == 1
    assert draft.evidence[0]["source"] == "发布门禁.md"
    assert "未通过校验的答案" not in draft.recommendation
    assert "已安全替换" in draft.decision_basis


def test_focused_retrieval_uses_pipeline_where_argument():
    user = User(
        id="owner",
        username="owner",
        email="owner@example.com",
        role="admin",
        department="",
        is_admin=True,
        is_active=True,
    )

    class Pipeline:
        def answer(self, *args, **kwargs):
            return {"answer": "未找到相关信息", "sources": [], "raw_hits": []}

        def _retrieve(self, query, top_k, where, allowed_groups=None):
            assert query
            assert top_k >= 1
            assert where is None
            return [
                SimpleNamespace(
                    text="容量压测和回滚演练通过后才能发布。",
                    score=0.88,
                    metadata={"source": "容量门禁.md"},
                )
            ]

    draft = generate_decision_draft(
        user=user,
        question="是否允许发布？",
        pipeline=Pipeline(),
    )
    assert draft.evidence[0]["source"] == "容量门禁.md"


def test_empty_agent_answer_uses_role_specific_grounded_fallback():
    user = User(
        id="owner",
        username="owner",
        email="owner@example.com",
        role="admin",
        department="product",
        is_admin=True,
        is_active=True,
    )
    agent = SavedAgent(
        id="agent-product",
        user_id=user.id,
        name="产品需求负责人",
        role_code="product-owner",
        department="product",
        instructions="负责定义可验证的产品目标、验收标准和发布条件。",
        status="active",
    )

    class Pipeline:
        def answer(self, *args, **kwargs):
            return {
                "answer": "",
                "sources": [
                    {
                        "source": "product_owner_standard.md",
                        "snippet": "发布决策必须先确认验收指标、灰度范围、停止条件、回滚责任人和人工审批链。",
                        "score": 0.91,
                    }
                ],
                "raw_hits": [],
                "verification": {"status": "verified"},
            }

    draft = generate_decision_draft(
        user=user,
        question="是否批准全量发布？",
        event_summary="容量与回滚证据未完成。",
        agent=agent,
        pipeline=Pipeline(),
    )

    assert "产品需求负责人岗位职责认领" in draft.recommendation
    assert "1 条可核验依据" in draft.recommendation
    assert "验收指标、灰度范围、停止条件" in draft.recommendation
    assert "人类审批" in draft.recommendation
