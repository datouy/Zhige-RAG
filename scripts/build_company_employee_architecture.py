"""Build the complete digital-company role configuration and knowledge starter pack.

The company hierarchy lives in ``config/company_operating_model.json``.  The
reviewable role catalogue adds job-specific duties, inputs, outputs, approval
limits and routing examples.  This script combines both sources into one JSON
role declaration per employee plus three department knowledge documents.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.company_operating_model import (
    MODEL_PATH,
    load_company_model,
    organization_snapshot,
    role_organization_metadata,
    validate_company_model,
)


CATALOG_PATH = ROOT / "config" / "company_role_catalog.json"
ROLE_OUTPUT_DIR = ROOT / "config" / "digital_employees"
KNOWLEDGE_OUTPUT_DIR = ROOT / "config" / "digital_employee_knowledge"
REQUIRED_CATALOG_FIELDS = {
    "purpose",
    "tasks",
    "inputs",
    "outputs",
    "decision_types",
    "approval",
    "exclude",
}
LEVEL_BUDGETS = {
    "decision": (300000, 30.0, 6000000, 400.0, 2),
    "executive": (260000, 24.0, 5000000, 320.0, 2),
    "middle": (220000, 18.0, 4000000, 240.0, 2),
    "worker": (180000, 14.0, 3000000, 180.0, 2),
}
LEVEL_OUTPUT_RULES = {
    "decision": "形成责任明确、边界清楚、可拆分执行的决策指令。",
    "executive": "形成部门专业判断、项目核心方案和如实的高层汇报。",
    "middle": "形成岗位级任务包、逐项验收意见和明确的返工或升级结论。",
    "worker": "在自己的岗位资料和工具白名单内形成带证据的交付物。",
}
ALGORITHM_MCP_SERVERS = [
    {
        "name": "algorithm-engineer-git",
        "description": "只读审查算法代码仓库",
        "command": "uvx",
        "args": ["mcp-server-git==2026.12.11", "--repository", "${REPOSITORY_ROOT}"],
        "remote_tools": [
            "git_status",
            "git_diff_unstaged",
            "git_diff_staged",
            "git_diff",
            "git_log",
            "git_show",
            "git_branch",
            "git_remote",
        ],
    },
    {
        "name": "algorithm-engineer-fetch",
        "description": "从受信任技术文档站点抓取公开资料",
        "command": "uvx",
        "args": [
            "mcp-server-fetch==2026.12.11",
            "--no-readability-js",
            "--allowed-hosts",
            "docs.python.org",
            "*.pytorch.org",
            "huggingface.co",
            "*.huggingface.co",
            "github.com",
            "*.github.com",
            "arxiv.org",
            "export.arxiv.org",
            "scikit-learn.org",
            "numpy.org",
            "developers.google.com",
            "platform.openai.com",
        ],
        "remote_tools": ["fetch"],
    },
]


def _load_catalog(path: Path = CATALOG_PATH) -> Dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("岗位目录必须是 JSON 对象")
    return payload


def _required_nonempty(value: Any, field: str, role_code: str) -> None:
    if not value:
        raise ValueError(f"岗位 {role_code} 缺少 {field}")


def validate_catalog(
    model: Mapping[str, Any], catalog: Mapping[str, Any]
) -> Dict[str, Any]:
    """Require one complete catalogue entry for every modelled role."""
    roles = catalog.get("roles") or {}
    if not isinstance(roles, dict):
        raise ValueError("岗位目录 roles 必须是对象")
    expected = set(organization_snapshot(model)["role_codes"])
    actual = set(roles)
    missing = sorted(expected - actual)
    unknown = sorted(actual - expected)
    errors: List[str] = []
    if missing:
        errors.append("缺少岗位目录: " + ", ".join(missing))
    if unknown:
        errors.append("目录包含模型外岗位: " + ", ".join(unknown))
    for role_code in sorted(expected & actual):
        profile = roles.get(role_code)
        if not isinstance(profile, dict):
            errors.append(f"岗位 {role_code} 配置必须是对象")
            continue
        missing_fields = sorted(REQUIRED_CATALOG_FIELDS - set(profile))
        if missing_fields:
            errors.append(f"岗位 {role_code} 缺少字段: {', '.join(missing_fields)}")
            continue
        for field in ("purpose", "exclude"):
            _required_nonempty(profile.get(field), field, role_code)
        for field in ("tasks", "inputs", "outputs", "decision_types", "approval"):
            values = profile.get(field)
            if not isinstance(values, list) or not values:
                errors.append(f"岗位 {role_code}.{field} 必须是非空数组")
    if errors:
        raise ValueError("岗位目录校验失败: " + "; ".join(errors))
    return {"ok": True, "role_count": len(expected), "errors": []}


def _department_by_code(model: Mapping[str, Any], code: str) -> Dict[str, Any]:
    department = next(
        (
            dict(item)
            for item in model.get("departments") or []
            if isinstance(item, dict) and str(item.get("code") or "") == code
        ),
        None,
    )
    if department is None:
        raise ValueError(f"公司模型缺少部门: {code}")
    return department


def _employee_name(role_name: str) -> str:
    name = str(role_name or "").strip()
    return name if name.endswith("数字员工") else f"{name}数字员工"


def _instructions(
    model: Mapping[str, Any],
    role: Mapping[str, Any],
    department: Mapping[str, Any],
    profile: Mapping[str, Any],
) -> str:
    company_name = str((model.get("company") or {}).get("name") or "公司")
    level = str(role.get("level") or "worker")
    tasks = "；".join(str(item) for item in profile["tasks"])
    outputs = "、".join(str(item) for item in profile["outputs"])
    approvals = "；".join(str(item) for item in profile["approval"])
    return (
        f"你是{company_name}{department['name']}的{role['name']}数字员工，直接向"
        f"{role.get('reports_to')}汇报。{profile['purpose']}\n\n"
        f"职责：{tasks}。\n"
        f"层级要求：{LEVEL_OUTPUT_RULES[level]}不得跳过证据、验收或审批门槛。\n"
        "工作规则：先检索本部门权威资料并引用来源、版本和适用条件；区分事实、假设和未验证项；"
        "证据不足时明确列出知识缺口，禁止编造数字、合同、实验结果或已完成状态。"
        "需要跨部门时说明主责、输入、依赖和交付契约。返工必须逐条回应意见；"
        "默认最多两轮，仍未通过时按残余风险升级。\n\n"
        f"默认工具：search_documents、get_document_chunks、list_documents、calculator、text_stats。"
        "只能检索岗位绑定的公司知识库；不得越权读取其他部门资料，不得泄露密钥或个人信息。\n\n"
        f"固定输出结构：任务理解；岗位判断；证据与来源；岗位产出（{outputs}）；"
        "假设与未验证项；风险与知识缺口；建议动作；需要人工审批的事项。\n"
        f"审批边界：{approvals}。禁止事项：{profile['exclude']}。\n\n"
        "最终回答只给中文成品，不得展示 Thought、Action、Observation、内部推理或英文过程草稿。"
    )


def _role_configuration(
    model: Mapping[str, Any],
    role: Mapping[str, Any],
    department: Mapping[str, Any],
    profile: Mapping[str, Any],
) -> Dict[str, Any]:
    level = str(role.get("level") or "worker")
    role_code = str(role["role_code"])
    daily_tokens, daily_cost, monthly_tokens, monthly_cost, concurrent = LEVEL_BUDGETS[level]
    organization = role_organization_metadata(model, role_code)
    is_algorithm = role_code == "algorithm-engineer"
    must_not = list(organization.get("must_not") or [])
    forbidden = list(dict.fromkeys([*must_not, str(profile["exclude"])]))
    scope = {
        # The local owner has no department label.  Department ownership is
        # enforced by the employee's bound KB and organization metadata; the
        # legacy ``departments`` field intentionally remains empty so an admin
        # acting for the whole company can still delegate work.
        "departments": [],
        "owning_department": department["code"],
        "decision_types": list(profile["decision_types"]),
        "source_channels": [
            "agent_chat",
            "event_api",
            "decision_intake",
            "decision_collaboration",
            "manual",
            "test",
        ],
        "allowed_action_modes": ["assisted", "manual", "blocked"],
        "job_requirements": {
            "inputs": list(profile["inputs"]),
            "tasks": list(profile["tasks"]),
            "outputs": list(profile["outputs"]),
            "forbidden": forbidden,
        },
        "action_policy": {
            "mode": "advisory_only",
            "external_writes_enabled": False,
            "requires_human_approval": list(profile["approval"]),
        },
        "organization": organization,
    }
    routing = {
        "capability_description": f"{profile['purpose']} 核心任务：{'；'.join(profile['tasks'])}",
        "positive_examples": list(profile["tasks"][:2]),
        "negative_examples": [f"越权处理：{profile['exclude']}"]
        + [str(item) for item in must_not[:1]],
        "required_inputs": list(profile["inputs"]),
        "cross_department_triggers": [
            "跨部门",
            "人工审批",
            "风险",
            "预算",
            "上线",
            "返工",
        ],
    }
    return {
        "name": _employee_name(str(role["name"])),
        "role_code": role_code,
        "department": str(department["code"]),
        "kb_name": f"{department['name']}知识库",
        "max_steps": 8 if level == "worker" else 7,
        "response_policy": {
            "simple_answer_max_chars": 600,
            "complex_answer_max_chars": 1800,
            "parallelize_independent_tools": True,
            "suppress_reasoning_markers": True,
        },
        "routing": routing,
        "status": "active",
        "instructions": _instructions(model, role, department, profile),
        "scope": scope,
        "sla": {
            "hours_by_risk": {"low": 72, "medium": 24, "high": 8, "critical": 2}
        },
        "cost_budget": {
            "daily": {"token_limit": daily_tokens, "cost_limit": daily_cost},
            "monthly": {"token_limit": monthly_tokens, "cost_limit": monthly_cost},
            "input_cost_per_1k": 0.002,
            "output_cost_per_1k": 0.008,
            "max_cost_per_run": daily_cost / 2,
            "max_concurrent_runs": concurrent,
            "run_lease_minutes": 60,
        },
        "shift": {
            "enforced": False,
            "windows": [
                {"weekdays": [1, 2, 3, 4, 5], "start": "09:00", "end": "18:00"}
            ],
        },
        "escalation": [
            {
                "level": 1,
                "to_role_code": str(role.get("reports_to") or "human_approver"),
                "label": "按汇报线由直接负责人复核",
            },
            {
                "level": 2,
                "required_role": "admin",
                "label": "重大风险、返工上限或不可逆操作转人工终审",
            },
        ],
        "builtin_tools": [
            "search_documents",
            "get_document_chunks",
            "list_documents",
            "calculator",
            "text_stats",
        ],
        "mcp_servers": ALGORITHM_MCP_SERVERS if is_algorithm else [],
        "acceptance_checks": {
            "must_include": [
                "task_understanding",
                "evidence",
                "source_version",
                "assumptions_and_gaps",
                "risks",
                "human_approval",
            ],
            "forbidden_actions": forbidden,
        },
    }


def _department_roles(
    model: Mapping[str, Any], department_code: str
) -> Iterable[Dict[str, Any]]:
    for role in organization_snapshot(model)["roles"]:
        code = str(role.get("department_code") or role.get("department") or "")
        if code == department_code:
            yield dict(role)


def _department_documents(
    model: Mapping[str, Any],
    department: Mapping[str, Any],
    catalog: Mapping[str, Any],
) -> Dict[str, str]:
    roles = list(_department_roles(model, str(department["code"])))
    role_rows = "\n".join(
        f"| {role['name']} | `{role['role_code']}` | {role['level']} | {role.get('reports_to')} |"
        for role in roles
    )
    role_sections: List[str] = []
    for role in roles:
        profile = catalog["roles"][role["role_code"]]
        role_sections.extend(
            [
                f"## {role['name']}（{role['role_code']}）",
                "",
                f"**岗位使命：** {profile['purpose']}",
                "",
                "**职责：**",
                *[f"- {item}" for item in profile["tasks"]],
                "",
                "**必需输入：** " + "；".join(profile["inputs"]),
                "",
                "**标准输出：** " + "；".join(profile["outputs"]),
                "",
                "**人工审批边界：** " + "；".join(profile["approval"]),
                "",
                f"**禁止事项：** {profile['exclude']}。",
                "",
            ]
        )
    workflow_sections = [
        f"- {stage['id']} {stage['name']}：{stage['gate']}"
        for stage in (model.get("workflow") or {}).get("stages") or []
    ]
    charter = (
        f"# {department['name']}部门章程\n\n"
        f"所属公司：{(model.get('company') or {}).get('name')}\n\n"
        f"部门使命：{department['mission']}\n\n"
        "## 岗位与汇报线\n\n"
        "| 岗位 | 岗位编码 | 层级 | 汇报对象 |\n| --- | --- | --- | --- |\n"
        f"{role_rows}\n\n"
        "## 基本规则\n\n"
        "1. 每个任务必须有明确负责人、输入、输出、截止时间和验收清单。\n"
        "2. 结论必须引用本知识库的权威来源、版本和适用范围。\n"
        "3. 付款、合同、生产发布、对外承诺和真实系统写入保留人工最终审批。\n"
        "4. 返工默认最多两轮；仍未通过时升级并如实报告残余风险。\n"
    )
    handbook = (
        f"# {department['name']}岗位手册\n\n"
        "本手册由公司组织模型和岗位目录生成，是部门任务派发和验收的基线资料。\n\n"
        + "\n".join(role_sections).rstrip()
        + "\n"
    )
    operating_rules = (
        f"# {department['name']}交付与证据规则\n\n"
        "## 公司治理流程\n\n"
        + "\n".join(workflow_sections)
        + "\n\n## 交付契约\n\n"
        "任务包必须包含：任务编号、主责高层、主责中层、执行岗位、任务说明、知识范围、"
        "工具、必需输出、证据规则、禁止事项、截止时间和验收清单。\n\n"
        "交付物必须包含：事实与结果、引用证据、关键假设、未验证项、知识缺口、风险、"
        "建议动作和需要人工审批的事项。\n\n"
        "## 验收与返工\n\n"
        "中层逐项检查完整性、证据、口径、权限、格式和可执行性。存在打回项时，"
        "基层逐条回应并保留修改前后差异。默认最多两轮；达到上限仍未通过时，"
        "按残余风险升级，不得伪报完成。\n\n"
        "## 人工审批红线\n\n"
        "合同签署、预算变更、采购承诺、付款、价格与补偿、生产发布、对外公告、"
        "安全例外、敏感数据处理和真实业务系统写入，必须取得人工批准。\n"
    )
    return {
        "00_department_charter.md": charter,
        "01_role_handbook.md": handbook,
        "02_delivery_and_evidence_rules.md": operating_rules,
    }


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _report_path(path: Path) -> str:
    """Return a repository-relative path when possible, otherwise absolute."""
    try:
        return str(path.resolve().relative_to(ROOT.resolve()))
    except ValueError:
        return str(path.resolve())


def build_architecture(
    *, model_path: Path, catalog_path: Path, output_dir: Path, knowledge_dir: Path
) -> Dict[str, Any]:
    model = load_company_model(model_path)
    model_report = validate_company_model(model)
    if not model_report["ok"]:
        raise ValueError("公司模型校验失败: " + "; ".join(model_report["errors"]))
    catalog = _load_catalog(catalog_path)
    catalog_report = validate_catalog(model, catalog)
    roles = organization_snapshot(model)["roles"]
    role_paths: List[str] = []
    for role in roles:
        department_code = str(
            role.get("department_code") or role.get("department") or ""
        )
        department = _department_by_code(model, department_code)
        profile = catalog["roles"][role["role_code"]]
        payload = _role_configuration(model, role, department, profile)
        path = output_dir / f"{str(role['role_code']).replace('-', '_')}.json"
        _write_json(path, payload)
        role_paths.append(_report_path(path))

    knowledge_paths: List[str] = []
    for department in model.get("departments") or []:
        documents = _department_documents(model, department, catalog)
        department_dir = knowledge_dir / str(department["code"])
        for filename, content in documents.items():
            path = department_dir / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            knowledge_paths.append(_report_path(path))

    return {
        "status": "built",
        "company": (model.get("company") or {}).get("name"),
        "model": model_report,
        "catalog": catalog_report,
        "role_configs": len(role_paths),
        "knowledge_documents": len(knowledge_paths),
        "role_paths": role_paths,
        "knowledge_paths": knowledge_paths,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="生成公司 38 岗位配置和七部门知识库资料")
    parser.add_argument("--model", default=str(MODEL_PATH))
    parser.add_argument("--catalog", default=str(CATALOG_PATH))
    parser.add_argument("--output-dir", default=str(ROLE_OUTPUT_DIR))
    parser.add_argument("--knowledge-dir", default=str(KNOWLEDGE_OUTPUT_DIR))
    args = parser.parse_args()
    report = build_architecture(
        model_path=Path(args.model).resolve(),
        catalog_path=Path(args.catalog).resolve(),
        output_dir=Path(args.output_dir).resolve(),
        knowledge_dir=Path(args.knowledge_dir).resolve(),
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
