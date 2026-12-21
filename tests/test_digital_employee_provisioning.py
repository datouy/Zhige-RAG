from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from scripts.audit_digital_employee import audit_employee
from scripts.provision_digital_employee import _load_role, _resolve_placeholders
from src.db.models import Base, KnowledgeBase, MCPServer, SavedAgent, User


ROOT = Path(__file__).resolve().parent.parent
ROLE_PATH = ROOT / "config" / "digital_employees" / "algorithm_engineer.json"


def test_algorithm_employee_role_is_production_ready_declarative_config():
    role = _load_role(ROLE_PATH)
    assert role["role_code"] == "algorithm-engineer"
    assert "human_approval" in role["acceptance_checks"]["must_include"]
    assert all(
        marker in role["instructions"]
        for marker in ("可复现", "数据泄漏", "离线/在线评测", "回滚", "人工审批")
    )
    assert set(role["scope"]["allowed_action_modes"]) == {
        "assisted",
        "manual",
        "blocked",
    }
    assert role["max_steps"] <= 8
    assert role["response_policy"]["parallelize_independent_tools"] is True


def test_algorithm_employee_git_mcp_is_read_only_by_default():
    role = _load_role(ROLE_PATH)
    git_server = next(
        item for item in role["mcp_servers"] if item["name"] == "algorithm-engineer-git"
    )
    enabled = set(git_server["remote_tools"])
    assert {"git_status", "git_diff", "git_log", "git_show"} <= enabled
    assert enabled.isdisjoint({"git_add", "git_commit", "git_reset", "git_merge"})


def test_role_placeholders_resolve_without_leaking_environment_variables():
    value = {"args": ["--repository", "${REPOSITORY_ROOT}"]}
    resolved = _resolve_placeholders(
        value,
        {"REPOSITORY_ROOT": r"F:\project\Dtou\agent\ChineseRAGKB"},
    )
    assert resolved["args"][1] == r"F:\project\Dtou\agent\ChineseRAGKB"


def test_audit_accepts_a_fully_governed_employee_and_mcp_tool(monkeypatch):
    monkeypatch.setattr(
        "api.deps.get_runtime_config",
        lambda: {"llm": {"backend": "ollama", "ollama": {"base_url": "http://localhost"}}},
    )
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    try:
        user = User(
            id="user-1",
            username="owner",
            email="owner@example.com",
            role="admin",
            is_admin=True,
            is_active=True,
            department="algorithm",
        )
        kb = KnowledgeBase(
            id="kb-1",
            user_id=user.id,
            name="算法知识库",
            collection_name="test",
            is_default=True,
        )
        server = MCPServer(
            id="12345678-0000-0000-0000-000000000000",
            user_id=user.id,
            name="git",
            command="uvx",
            enabled=True,
            approval_status="approved",
        )
        agent = SavedAgent(
            id="agent-1",
            user_id=user.id,
            kb_id=kb.id,
            name="算法工程师",
            role_code="algorithm-engineer",
            department="algorithm",
            instructions="负责从业务问题定义到模型训练、评测、上线监控和回滚的完整算法工程流程。" * 3,
            allowed_tools_json='["search_documents", "mcp_12345678_git_status"]',
            scope_json='{"decision_types":["algorithm_code_review"],"acceptance_checks":{"must_include":["evidence"]},"response_policy":{"simple_answer_max_chars":600,"complex_answer_max_chars":1800}}',
            sla_json='{"hours_by_risk":{"high":8}}',
            cost_budget_json='{"monthly":{"token_limit":1000},"input_cost_per_1k":0.002,"output_cost_per_1k":0.008,"max_cost_per_run":1,"max_concurrent_runs":2}',
            shift_json='{"enforced":false,"windows":[]}',
            escalation_json='[{"level":1,"department":"algorithm"}]',
            status="active",
        )
        db.add_all([user, kb, server, agent])
        db.commit()
        report = audit_employee(db, agent)
        assert report["status"] == "ready"
        assert report["failures"] == 0
        assert any(item["name"] == "mcp_authorization" for item in report["checks"])
    finally:
        db.close()
