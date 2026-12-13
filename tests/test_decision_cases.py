from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.db.models import Base, User
from src.decision_cases import (
    DecisionCaseError,
    create_decision_case,
    decision_case_summary,
    decision_case_to_dict,
    record_decision_outcome,
    review_decision_case,
    visible_decision_cases,
)
from src.utils import utcnow


@pytest.fixture()
def db_session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()


def _user(user_id: str, role: str = "editor", admin: bool = False) -> User:
    return User(
        id=user_id,
        username=user_id,
        email=f"{user_id}@example.com",
        role=role,
        is_admin=admin,
        is_active=True,
    )


def test_decision_case_forces_high_risk_review_and_serializes_evidence(db_session):
    db_session.add(_user("owner"))
    db_session.commit()
    due_at = utcnow() - timedelta(hours=1)

    row = create_decision_case(
        db_session,
        created_by="owner",
        title="合同付款例外",
        decision_type="contract_exception",
        question="是否允许供应商预付款从 30% 提高到 50%？",
        risk_level="high",
        action_mode="assisted",
        evidence=[{"source": "采购制度.md", "quote": "预付款原则上不超过 30%"}],
        options=[{"id": "a", "label": "批准", "impact": "缩短交付周期"}],
        recommendation="先补充担保条款，再按 50% 预付款审批。",
        requires_approval=False,
        sla_due_at=due_at,
    )

    assert row.status == "pending_review"
    assert row.requires_approval is True
    payload = decision_case_to_dict(row)
    assert payload["evidence"][0]["source"] == "采购制度.md"
    assert payload["sla_overdue"] is True


def test_decision_case_review_outcome_and_summary(db_session):
    reviewer = _user("reviewer", admin=True)
    db_session.add(reviewer)
    db_session.commit()
    row = create_decision_case(
        db_session,
        created_by=reviewer.id,
        title="客户续约折扣",
        decision_type="renewal_pricing",
        question="年付客户要求额外 8% 折扣，是否批准？",
        risk_level="medium",
        action_mode="manual",
        recommendation="批准 5%，保留 3% 作为履约奖励。",
    )

    row = review_decision_case(
        db_session,
        row=row,
        reviewer=reviewer,
        action="approve",
        note="按建议执行",
    )
    assert row.status == "approved"

    row = record_decision_outcome(
        db_session,
        row=row,
        outcome_status="succeeded",
        summary="客户接受方案并完成续约。",
        metrics={"decision_latency_minutes": 18, "rework_count": 0},
    )
    assert row.status == "completed"
    assert row.outcome_status == "succeeded"

    summary = decision_case_summary([row])
    assert summary["outcome_recorded"] == 1
    assert summary["outcome_success_rate"] == 1.0
    assert summary["by_action_mode"]["manual"] == 1


def test_critical_case_requires_admin_and_visibility_is_scoped(db_session, monkeypatch):
    monkeypatch.setenv("ZHIGE_AUTH_MODE", "team")
    editor = _user("editor")
    admin = _user("admin", role="admin", admin=True)
    other = _user("other")
    db_session.add_all([editor, admin, other])
    db_session.commit()

    row = create_decision_case(
        db_session,
        created_by=editor.id,
        title="生产变更",
        decision_type="production_change",
        question="是否在交易高峰前执行数据库迁移？",
        risk_level="critical",
        action_mode="blocked",
    )

    with pytest.raises(DecisionCaseError, match="管理员复核"):
        review_decision_case(
            db_session,
            row=row,
            reviewer=editor,
            action="approve",
        )

    reviewed = review_decision_case(
        db_session,
        row=row,
        reviewer=admin,
        action="approve",
        note="只允许在维护窗口执行",
    )
    assert reviewed.reviewed_by == admin.id
    assert visible_decision_cases(db_session, editor).count() == 1
    assert visible_decision_cases(db_session, other).count() == 0
    assert visible_decision_cases(db_session, admin).count() == 1


def test_reviewed_case_accepts_ledger_outcome(db_session):
    reviewer = _user("owner", admin=True)
    db_session.add(reviewer)
    db_session.commit()
    row = create_decision_case(
        db_session,
        created_by=reviewer.id,
        title="订单异常",
        decision_type="order_exception",
        question="订单已延迟两天，是否空运补货？",
        risk_level="medium",
        action_mode="assisted",
    )
    row = review_decision_case(
        db_session, row=row, reviewer=reviewer, action="approve"
    )
    with pytest.raises(DecisionCaseError, match="执行结果说明不能为空"):
        record_decision_outcome(
            db_session,
            row=row,
            outcome_status="failed",
            summary=" ",
        )
