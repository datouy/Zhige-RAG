"""Company hierarchy and workflow model for digital employees.

The operating model is declarative so that organization structure, reporting
lines and task gates can be reviewed without reading prompt text.  It is stored
in ``config/company_operating_model.json`` and embedded into each employee's
``scope_json.organization`` by ``scripts/apply_company_model.py``.
"""
from __future__ import annotations

import json
from collections import Counter, deque
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set


MODEL_PATH = Path(__file__).resolve().parent.parent / "config" / "company_operating_model.json"
LEVEL_CODES = ("decision", "executive", "middle", "worker")
REQUIRED_STAGE_IDS = {
    "D1",
    "D2",
    "D3",
    "E1",
    "E2",
    "P1",
    "W1",
    "M1",
    "W2",
    "E3",
    "H1",
    "A1",
    "L1",
}
REQUIRED_CONTRACT_FIELDS = {
    "customer_request": {"task_id", "customer", "request", "business_goal", "deadline", "constraints"},
    "decision_directive": {"intent", "departments", "work_packages", "kpis", "budget", "risk_level", "approval_boundary"},
    "project_charter": {"customer_intent", "scope", "deliverables", "metrics", "risks", "acceptance_criteria"},
    "department_brief": {"worker", "task", "knowledge_scope", "tools", "required_output", "evidence_rules", "forbidden_actions", "acceptance_checklist"},
    "work_product": {"task_id", "agent_id", "result", "evidence", "assumptions", "gaps", "risks"},
    "quality_review": {"task_id", "reviewer_id", "result", "checklist", "rejected_items", "required_fixes", "rework_cycle"},
    "executive_brief": {"completed", "outcomes", "evidence_summary", "residual_risks", "approval_requests", "recommended_next_step"},
}


def load_company_model(path: Optional[Path] = None) -> Dict[str, Any]:
    """Load and parse the company model, rejecting non-object roots."""
    source = Path(path or MODEL_PATH)
    payload = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("公司组织模型必须是 JSON 对象")
    return payload


def _nonempty(value: Any) -> bool:
    return bool(str(value or "").strip())


def _find_duplicates(values: Iterable[str]) -> List[str]:
    return sorted(value for value, count in Counter(values).items() if count > 1)


def _iter_level_roles(model: Mapping[str, Any]) -> Iterable[Dict[str, Any]]:
    """Yield every role with its organization level and department attached."""
    decision = dict(model.get("decision_body") or {})
    if decision:
        yield {
            **decision,
            "level": "decision",
            "reports_to": "customer",
        }
    for department in model.get("departments") or []:
        if not isinstance(department, dict):
            continue
        roles = department.get("level_roles") or {}
        for level in ("executive", "middle", "worker"):
            for raw in roles.get(level) or []:
                if isinstance(raw, dict):
                    yield {
                        **raw,
                        "level": level,
                        "department_code": department.get("code"),
                    }


def organization_snapshot(model: Mapping[str, Any]) -> Dict[str, Any]:
    """Return a stable role index used by provisioning and review tools."""
    roles = list(_iter_level_roles(model))
    return {
        "company": model.get("company") or {},
        "levels": model.get("levels") or [],
        "roles": roles,
        "role_codes": [str(role.get("role_code") or "") for role in roles],
        "counts": {
            level: sum(1 for role in roles if role.get("level") == level)
            for level in LEVEL_CODES
        },
    }


def validate_company_model(model: Mapping[str, Any]) -> Dict[str, Any]:
    """Validate levels, reporting lines, concurrency rules and stage gates."""
    errors: List[str] = []
    warnings: List[str] = []

    def require(condition: bool, message: str) -> None:
        if not condition:
            errors.append(message)

    require(bool(model.get("schema_version")), "缺少 schema_version")
    company = model.get("company") or {}
    require(bool(company.get("name")), "缺少公司名称")
    require(bool(company.get("operating_principle")), "缺少公司运行原则")

    levels = [item for item in (model.get("levels") or []) if isinstance(item, dict)]
    level_codes = [str(item.get("code") or "") for item in levels]
    require(set(level_codes) == set(LEVEL_CODES), f"层级必须且只能包含 {', '.join(LEVEL_CODES)}")
    require(not _find_duplicates(level_codes), "层级编码重复")
    require(
        [int(item.get("rank") or 0) for item in levels] == [4, 3, 2, 1],
        "层级 rank 必须按决策层、高层、中层、基层从 4 到 1 排列",
    )

    departments = [item for item in (model.get("departments") or []) if isinstance(item, dict)]
    require(bool(departments), "至少需要一个部门")
    department_codes = [str(item.get("code") or "") for item in departments]
    require(not _find_duplicates(department_codes), "部门编码重复")

    decision = model.get("decision_body") or {}
    decision_role = str(decision.get("role_code") or "")
    require(bool(decision_role), "缺少决策机构 role_code")
    require(str(decision.get("department") or "") in department_codes, "决策机构所属部门不存在")

    roles = list(_iter_level_roles(model))
    role_codes = [str(role.get("role_code") or "") for role in roles]
    require(not _find_duplicates(role_codes), f"岗位编码重复: {', '.join(_find_duplicates(role_codes))}")
    known_roles = set(role_codes)

    for department in departments:
        dep_code = str(department.get("code") or "")
        dep_name = str(department.get("name") or dep_code)
        require(bool(department.get("mission")), f"部门 {dep_name} 缺少 mission")
        level_roles = department.get("level_roles") or {}
        executive = [item for item in (level_roles.get("executive") or []) if isinstance(item, dict)]
        middle = [item for item in (level_roles.get("middle") or []) if isinstance(item, dict)]
        workers = [item for item in (level_roles.get("worker") or []) if isinstance(item, dict)]
        require(bool(executive), f"部门 {dep_name} 缺少高层岗位")
        require(bool(middle), f"部门 {dep_name} 缺少中层岗位")
        require(bool(workers), f"部门 {dep_name} 缺少基层岗位")

        executive_codes = {str(item.get("role_code") or "") for item in executive}
        middle_codes = {str(item.get("role_code") or "") for item in middle}
        for role in executive:
            require(
                str(role.get("reports_to") or "") == decision_role,
                f"部门 {dep_name} 的高层 {role.get('role_code')} 必须向决策机构汇报",
            )
        for role in middle:
            require(
                str(role.get("reports_to") or "") in executive_codes,
                f"部门 {dep_name} 的中层 {role.get('role_code')} 必须向本部门高层汇报",
            )
        for role in workers:
            require(
                str(role.get("reports_to") or "") in middle_codes,
                f"部门 {dep_name} 的基层 {role.get('role_code')} 必须向本部门中层汇报",
            )

    for role in roles:
        parent = str(role.get("reports_to") or "")
        if role.get("level") == "decision":
            continue
        require(parent in known_roles or parent == decision_role, f"岗位 {role.get('role_code')} 的汇报对象不存在: {parent}")
        if not _nonempty(role.get("role_code")):
            errors.append("存在未配置 role_code 的岗位")

    package_policy = model.get("work_package_policy") or {}
    for field in ("max_concurrent_departments", "max_workers_per_package", "manager_agents_per_package"):
        try:
            value = int(package_policy.get(field))
        except (TypeError, ValueError):
            value = 0
        require(value > 0, f"work_package_policy.{field} 必须为正整数")
    require(int(package_policy.get("max_concurrent_departments") or 0) <= 3, "首批责任部门不能超过 3 个")
    require(int(package_policy.get("max_workers_per_package") or 0) <= 3, "单个工作包基层岗位不能超过 3 个")
    require(int(package_policy.get("manager_agents_per_package") or 0) <= 1, "单个工作包最多配置 1 个经理 Agent")
    require(1 <= int(package_policy.get("default_rework_cycles") or 0) <= 5, "默认返工次数必须在 1 到 5 之间")

    workflow = model.get("workflow") or {}
    stages = [item for item in (workflow.get("stages") or []) if isinstance(item, dict)]
    stage_ids = [str(item.get("id") or "") for item in stages]
    require(REQUIRED_STAGE_IDS <= set(stage_ids), f"缺少流程阶段: {', '.join(sorted(REQUIRED_STAGE_IDS - set(stage_ids)))}")
    require(not _find_duplicates(stage_ids), f"流程阶段 ID 重复: {', '.join(_find_duplicates(stage_ids))}")
    for stage in stages:
        stage_id = str(stage.get("id") or "")
        require(str(stage.get("owner_level") or "") in LEVEL_CODES, f"阶段 {stage_id} 的 owner_level 无效")
        for field in ("name", "owner", "input", "output", "gate"):
            require(_nonempty(stage.get(field)), f"阶段 {stage_id} 缺少 {field}")

    transitions = [item for item in (workflow.get("transitions") or []) if isinstance(item, dict)]
    require(bool(transitions), "缺少流程转换")
    graph: Dict[str, Set[str]] = {stage_id: set() for stage_id in stage_ids}
    loop_edges: Set[tuple[str, str]] = set()
    for transition in transitions:
        source = str(transition.get("from") or "")
        target = str(transition.get("to") or "")
        require(source in set(stage_ids), f"流程转换起点不存在: {source}")
        require(target in set(stage_ids), f"流程转换终点不存在: {target}")
        require(bool(transition.get("condition")), f"转换 {source}->{target} 缺少 condition")
        if source in graph and target in graph:
            graph[source].add(target)
        if transition.get("loop"):
            loop_edges.add((source, target))
    require(("M1", "W2") in loop_edges, "缺少中层打回到基层返工的循环")
    require(("W2", "M1") in loop_edges, "缺少基层返工后复验的循环")
    require(any(item.get("from") == "M1" and item.get("to") == "E3" for item in transitions), "缺少验收通过后高层汇报")

    reachable: Set[str] = set()
    queue = deque(["D1"] if "D1" in graph else [])
    while queue:
        current = queue.popleft()
        if current in reachable:
            continue
        reachable.add(current)
        queue.extend(sorted(graph.get(current, set()) - reachable))
    unreachable = set(stage_ids) - reachable
    require(not unreachable, f"从 D1 无法到达阶段: {', '.join(sorted(unreachable))}")

    contracts = model.get("contracts") or {}
    for contract_name, required_fields in REQUIRED_CONTRACT_FIELDS.items():
        actual = set(contracts.get(contract_name) or [])
        missing = sorted(required_fields - actual)
        require(not missing, f"契约 {contract_name} 缺少字段: {', '.join(missing)}")

    snapshot = organization_snapshot(model)
    if snapshot["counts"].get("decision") != 1:
        warnings.append("建议只配置一个决策机构 Agent，避免责任分裂")

    return {
        "ok": not errors,
        "schema_version": model.get("schema_version"),
        "company": company.get("name"),
        "department_count": len(departments),
        "role_counts": snapshot["counts"],
        "stage_count": len(stages),
        "transition_count": len(transitions),
        "errors": errors,
        "warnings": warnings,
    }


def role_organization_metadata(model: Mapping[str, Any], role_code: str) -> Dict[str, Any]:
    """Build the JSON block embedded into SavedAgent.scope_json."""
    for role in _iter_level_roles(model):
        if str(role.get("role_code") or "") != role_code:
            continue
        level_code = str(role.get("level") or "")
        level = next((item for item in model.get("levels") or [] if item.get("code") == level_code), {})
        department_code = str(role.get("department_code") or role.get("department") or "")
        department = next(
            (item for item in model.get("departments") or [] if item.get("code") == department_code),
            {},
        )
        return {
            "model_version": model.get("schema_version"),
            "company_code": str((model.get("company") or {}).get("code") or ""),
            "company_name": str((model.get("company") or {}).get("name") or ""),
            "level": level_code,
            "level_name": level.get("name"),
            "department_code": department_code,
            "department_name": department.get("name"),
            "reports_to": role.get("reports_to"),
            "authority": level.get("authority"),
            "must_not": list(level.get("must_not") or []),
        }
    raise KeyError(f"岗位不存在: {role_code}")


__all__ = [
    "LEVEL_CODES",
    "MODEL_PATH",
    "REQUIRED_STAGE_IDS",
    "load_company_model",
    "organization_snapshot",
    "role_organization_metadata",
    "validate_company_model",
]
