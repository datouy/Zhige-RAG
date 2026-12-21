from __future__ import annotations

from pathlib import Path

from scripts.build_company_employee_architecture import (
    CATALOG_PATH,
    ROLE_OUTPUT_DIR,
    _load_catalog,
    build_architecture,
    validate_catalog,
)
from scripts.provision_digital_employee import _load_role
from src.company_operating_model import (
    MODEL_PATH,
    load_company_model,
    organization_snapshot,
    role_organization_metadata,
)


ROOT = Path(__file__).resolve().parent.parent


def test_role_catalog_covers_every_company_position():
    model = load_company_model()
    catalog = _load_catalog()
    report = validate_catalog(model, catalog)
    assert report == {"ok": True, "role_count": 38, "errors": []}
    assert len(organization_snapshot(model)["roles"]) == 38
    assert len(model["departments"]) == 7


def test_generated_role_declarations_are_complete_and_scoped(tmp_path):
    knowledge_dir = tmp_path / "knowledge"
    report = build_architecture(
        model_path=MODEL_PATH,
        catalog_path=CATALOG_PATH,
        output_dir=tmp_path / "roles",
        knowledge_dir=knowledge_dir,
    )
    assert report["role_configs"] == 38
    assert report["knowledge_documents"] == 21
    model = load_company_model()
    configs = [
        _load_role(path)
        for path in sorted((tmp_path / "roles").glob("*.json"))
    ]
    assert len(configs) == 38
    assert len({item["role_code"] for item in configs}) == 38
    for config in configs:
        assert config["status"] == "active"
        assert config["instructions"]
        assert config["scope"]["action_policy"]["external_writes_enabled"] is False
        assert config["scope"]["organization"] == role_organization_metadata(
            model, config["role_code"]
        )
        assert "human_approval" in config["acceptance_checks"]["must_include"]

    for code in (item["code"] for item in model["departments"]):
        files = sorted((knowledge_dir / code).glob("*.md"))
        assert len(files) == 3


def test_algorithm_employee_keeps_only_read_only_mcp_tools():
    role = _load_role(ROLE_OUTPUT_DIR / "algorithm_engineer.json")
    git_server = next(
        item for item in role["mcp_servers"] if item["name"] == "algorithm-engineer-git"
    )
    enabled = set(git_server["remote_tools"])
    assert {"git_status", "git_diff", "git_log", "git_show"} <= enabled
    assert enabled.isdisjoint({"git_add", "git_commit", "git_reset", "git_merge"})
    assert role["max_steps"] <= 8
    assert set(role["scope"]["allowed_action_modes"]) == {
        "assisted",
        "manual",
        "blocked",
    }


def test_role_catalogue_names_and_department_kbs_are_unique():
    model = load_company_model()
    catalog = _load_catalog()
    roles = organization_snapshot(model)["roles"]
    names = [str(item["name"]) for item in roles]
    assert len(names) == len(set(names))
    department_kbs = [f"{item['name']}知识库" for item in model["departments"]]
    assert len(department_kbs) == len(set(department_kbs))
    assert set(catalog["roles"]) == {str(item["role_code"]) for item in roles}
