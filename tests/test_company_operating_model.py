from src.company_operating_model import (
    load_company_model,
    organization_snapshot,
    role_organization_metadata,
    validate_company_model,
)


def test_company_operating_model_is_consistent_and_auditable():
    model = load_company_model()
    report = validate_company_model(model)
    assert report["ok"] is True, report["errors"]
    assert report["department_count"] >= 5
    assert report["role_counts"] == {
        "decision": 1,
        "executive": report["department_count"],
        "middle": report["role_counts"]["middle"],
        "worker": report["role_counts"]["worker"],
    }
    assert report["role_counts"]["middle"] >= report["department_count"]
    assert report["role_counts"]["worker"] > report["role_counts"]["middle"]

    snapshot = organization_snapshot(model)
    assert len(snapshot["role_codes"]) == len(set(snapshot["role_codes"]))

    worker = role_organization_metadata(model, "algorithm-engineer")
    assert worker["level"] == "worker"
    assert worker["department_code"] == "technology_data"
    assert worker["reports_to"] == "engineering-manager"
    assert worker["must_not"]
