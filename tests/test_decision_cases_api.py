from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from api.routes import decision_cases as routes
from src.db.models import Base, User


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
            id="api-user",
            username="api-user",
            email="api-user@example.com",
            role="admin",
            is_admin=True,
            is_active=True,
        )
        db.add(user)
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
            return db.query(User).filter(User.id == "api-user").one()

    app.dependency_overrides[routes.get_db] = get_db
    app.dependency_overrides[routes.require_editor] = current_user
    app.dependency_overrides[routes.require_viewer] = current_user
    return TestClient(app)


def test_decision_api_create_review_detail_events_and_outcome(monkeypatch):
    monkeypatch.setenv("ZHIGE_AUTH_MODE", "local")
    with _client() as client:
        created = client.post(
            "/api/v1/decision-cases",
            json={
                "title": "订单异常",
                "decision_type": "order_exception",
                "question": "是否空运补货？",
                "risk_level": "medium",
                "action_mode": "assisted",
                "visibility": "private",
                "requires_approval": True,
            },
        )
        assert created.status_code == 201, created.text
        case_id = created.json()["id"]
        assert created.json()["status"] == "pending_review"

        listed = client.get("/api/v1/decision-cases")
        assert listed.status_code == 200
        assert listed.json()["total"] == 1

        reviewed = client.post(
            f"/api/v1/decision-cases/{case_id}/review",
            json={"action": "approve", "note": "同意补货"},
        )
        assert reviewed.status_code == 200, reviewed.text
        assert reviewed.json()["status"] == "approved"

        detail = client.get(f"/api/v1/decision-cases/{case_id}")
        assert detail.status_code == 200
        assert any(item["event_type"] == "approval.approve" for item in detail.json()["events"])

        events = client.get(f"/api/v1/decision-cases/{case_id}/events")
        assert events.status_code == 200
        assert [item["sequence"] for item in events.json()["events"]] == [1, 2]

        outcome = client.post(
            f"/api/v1/decision-cases/{case_id}/outcome",
            json={
                "outcome_status": "succeeded",
                "summary": "已完成空运补货",
                "metrics": {"rework_count": 0},
            },
        )
        assert outcome.status_code == 200, outcome.text
        assert outcome.json()["status"] == "completed"

        summary = client.get("/api/v1/decision-cases/summary")
        assert summary.json()["completed"] == 1
        metrics = client.get("/api/v1/decision-cases/metrics")
        assert metrics.status_code == 200
        assert metrics.json()["outcome_success_rate"] == 1.0
