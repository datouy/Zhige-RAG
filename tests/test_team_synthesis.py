from src.team_synthesis import EmployeeFinding, synthesize


def test_manager_preserves_conflicting_final_decisions():
    findings = [
        EmployeeFinding(
            agent_id="product",
            agent_name="产品经理",
            role_code="product-manager",
            status="succeeded",
            answer="最终建议：可进入灰度，但必须补充停止条件。",
            evidence=[{"source": "product.md", "quote": "灰度规则"}],
        ),
        EmployeeFinding(
            agent_id="algorithm",
            agent_name="算法工程师",
            role_code="algorithm-engineer",
            status="succeeded",
            answer="最终建议：暂缓执行，容量压测证据不足。",
            evidence=[{"source": "benchmark.md", "quote": "压测缺失"}],
        ),
    ]

    manager = synthesize(
        findings=findings,
        required_role_codes=["product-manager", "algorithm-engineer"],
        claim_risk_level="medium",
    )

    assert manager.completion_status == "blocked"
    assert manager.unresolved_conflicts
    assert manager.decision == "转人工裁决"


def test_manager_does_not_treat_quoted_policy_as_employee_conflict():
    finding = EmployeeFinding(
        agent_id="algorithm",
        agent_name="算法工程师",
        role_code="algorithm-engineer",
        status="succeeded",
        answer=(
            "知识库原文：上线前必须监控；不得上线的情况包括未通过门禁。\n"
            "最终建议：可进入人工评审，暂缓执行并补齐门禁证据。"
        ),
        evidence=[{"source": "release.md", "quote": "门禁要求"}],
    )

    manager = synthesize(
        findings=[finding],
        required_role_codes=["algorithm-engineer"],
        claim_risk_level="high",
    )

    assert manager.completion_status == "ready_for_human_review"
    assert manager.unresolved_conflicts == []


def test_manager_requires_work_when_no_evidence_was_returned():
    finding = EmployeeFinding(
        agent_id="finance",
        agent_name="财务风险官",
        role_code="finance-risk",
        status="succeeded",
        answer="最终建议：暂缓执行，预算依据未验证。",
        evidence=[],
    )

    manager = synthesize(
        findings=[finding],
        required_role_codes=["finance-risk"],
        claim_risk_level="medium",
    )

    assert manager.completion_status == "needs_more_work"
    assert manager.completion_checks[1]["passed"] is False
