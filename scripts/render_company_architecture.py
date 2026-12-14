"""Render a standalone company architecture page from the JSON model."""
from __future__ import annotations

import argparse
import html
import json
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.company_operating_model import MODEL_PATH, load_company_model, validate_company_model


TEMPLATE_PATH = ROOT / "docs" / "assets" / "company_architecture.template.html"
OUTPUT_PATH = ROOT / "docs" / "company-architecture.html"
PHASES = (
    ("01", "客户任务受理", ("D1",)),
    ("02", "决策定责", ("D2", "D3")),
    ("03", "高层项目设计", ("E1", "E2")),
    ("04", "中层拆解派发", ("P1",)),
    ("05", "基层岗位执行", ("W1",)),
    ("06", "验收与返工", ("M1", "W2")),
    ("07", "高层汇报审批", ("E3", "H1")),
    ("08", "受控执行复盘", ("A1", "L1")),
)
CONTRACT_LABELS = {
    "customer_request": ("客户任务", "甲方 → 决策层"),
    "decision_directive": ("决策指令", "决策层 → 高层"),
    "project_charter": ("项目章程", "高层 → 决策层与中层"),
    "department_brief": ("岗位任务包", "中层 → 基层"),
    "work_product": ("工作产出", "基层 → 中层"),
    "quality_review": ("质量验收单", "中层 → 基层/高层"),
    "executive_brief": ("高管简报", "高层 → 决策层与客户"),
}


def _escape(value: Any) -> str:
    return html.escape(str(value or ""), quote=True)


def _role_count(model: Mapping[str, Any]) -> Dict[str, int]:
    departments = model.get("departments") or []
    return {
        "decision": 1 if (model.get("decision_body") or {}).get("role_code") else 0,
        "executive": sum(
            len((department.get("level_roles") or {}).get("executive") or [])
            for department in departments
        ),
        "middle": sum(
            len((department.get("level_roles") or {}).get("middle") or [])
            for department in departments
        ),
        "worker": sum(
            len((department.get("level_roles") or {}).get("worker") or [])
            for department in departments
        ),
    }


def _render_stats(model: Mapping[str, Any]) -> str:
    departments = model.get("departments") or []
    workflow = model.get("workflow") or {}
    counts = _role_count(model)
    stats = (
        (len(departments), "业务部门"),
        (sum(counts.values()), "组织岗位"),
        (len(workflow.get("stages") or []), "流程阶段"),
        (len(workflow.get("transitions") or []), "流转规则"),
    )
    return "".join(
        f'<div class="stat"><strong>{value}</strong><span>{_escape(label)}</span></div>'
        for value, label in stats
    )


def _render_role(role: Mapping[str, Any], level: str) -> str:
    return (
        f'<div class="org-node {level}">'
        f'<strong>{_escape(role.get("name"))}</strong>'
        f'<span>{_escape(role.get("role_code"))} · 汇报给 {_escape(role.get("reports_to"))}</span>'
        "</div>"
    )


def _render_departments(model: Mapping[str, Any]) -> str:
    cards: List[str] = []
    for department in model.get("departments") or []:
        roles = department.get("level_roles") or {}
        executive = "".join(_render_role(role, "executive") for role in roles.get("executive") or [])
        middle_roles = roles.get("middle") or []
        worker_roles = roles.get("worker") or []
        middle = "".join(_render_role(role, "middle") for role in middle_roles)
        workers = "".join(_render_role(role, "worker") for role in worker_roles)
        middle_class = " two" if len(middle_roles) > 1 else ""
        worker_class = " two" if len(worker_roles) > 1 else ""
        cards.append(
            '<article class="department-card">'
            '<header class="department-head">'
            f'<h3>{_escape(department.get("name"))}</h3>'
            f'<p>{_escape(department.get("mission"))}</p>'
            "</header>"
            '<div class="department-body">'
            '<section class="level-block executive"><div class="level-caption"><span class="level-dot"></span>高层领导</div>'
            f'<div class="role-stack">{executive}</div></section>'
            '<section class="level-block middle"><div class="level-caption"><span class="level-dot"></span>中层领导</div>'
            f'<div class="role-stack{middle_class}">{middle}</div></section>'
            '<section class="level-block worker"><div class="level-caption"><span class="level-dot"></span>基层员工</div>'
            f'<div class="role-stack{worker_class}">{workers}</div></section>'
            "</div></article>"
        )
    return "".join(cards)


def _stage_owner_name(model: Mapping[str, Any], stage: Mapping[str, Any]) -> str:
    code = str(stage.get("owner_level") or "")
    for level in model.get("levels") or []:
        if level.get("code") == code:
            return str(level.get("name") or code)
    return code


def _dedupe(values: Iterable[Any]) -> List[str]:
    return list(dict.fromkeys(str(value) for value in values if str(value or "").strip()))


def _render_phases(model: Mapping[str, Any]) -> str:
    stages = {str(stage.get("id")): stage for stage in (model.get("workflow") or {}).get("stages") or []}
    buttons: List[str] = []
    for index, (number, title, stage_ids) in enumerate(PHASES):
        selected = "true" if index == 0 else "false"
        owner = _stage_owner_name(model, stages.get(stage_ids[0], {}))
        buttons.append(
            f'<button class="phase-button" type="button" data-phase="{index}" aria-pressed="{selected}">'
            f'<span class="phase-no">{number}</span><strong>{_escape(title)}</strong>'
            f'<span>{_escape(owner)}</span></button>'
        )
    return "".join(buttons)


def _render_phase_details(model: Mapping[str, Any]) -> str:
    all_stages = {str(stage.get("id")): stage for stage in (model.get("workflow") or {}).get("stages") or []}
    details: List[str] = []
    for index, (number, title, stage_ids) in enumerate(PHASES):
        phase_stages = [all_stages[stage_id] for stage_id in stage_ids if stage_id in all_stages]
        owners = " → ".join(_dedupe(stage.get("owner") for stage in phase_stages))
        inputs = "；".join(_dedupe(stage.get("input") for stage in phase_stages))
        outputs = "；".join(_dedupe(stage.get("output") for stage in phase_stages))
        gates = "".join(f"<li>{_escape(stage.get('gate'))}</li>" for stage in phase_stages)
        loop = (
            '<div class="loop-banner"><strong>打回</strong>'
            "<span>逐条列出不合格项和修正期限，基层修改后再由同一中层复验。</span><strong>↺</strong></div>"
            if index == 5
            else ""
        )
        hidden = " hidden" if index else ""
        details.append(
            f'<article class="stage-detail phase-detail" data-phase="{index}"{hidden}>'
            f'<span class="section-kicker">Phase {number}</span><h3>{_escape(title)}</h3>'
            f'<div class="owner">责任链：{_escape(owners)}</div>'
            f'<div class="gate"><strong>进入下一阶段的门禁</strong><ul>{gates}</ul></div>'
            f'<div class="io-grid"><div class="io-box"><b>输入</b><span>{_escape(inputs)}</span></div>'
            f'<div class="io-box"><b>输出</b><span>{_escape(outputs)}</span></div></div>{loop}'
            "</article>"
        )
    return "".join(details)


def _render_contracts(model: Mapping[str, Any]) -> str:
    cards: List[str] = []
    for key, fields in (model.get("contracts") or {}).items():
        name, flow = CONTRACT_LABELS.get(key, (key, ""))
        field_markup = "".join(f"<code>{_escape(field)}</code>" for field in fields or [])
        cards.append(
            '<article class="contract-card">'
            f'<div class="flow-label">{_escape(flow)}</div><h3>{_escape(name)}</h3>'
            f'<div class="contract-fields">{field_markup}</div></article>'
        )
    return "".join(cards)


def render(
    model_path: Path = MODEL_PATH, template_path: Path = TEMPLATE_PATH
) -> str:
    model = load_company_model(model_path)
    validation = validate_company_model(model)
    if not validation["ok"]:
        raise ValueError("公司模型校验失败: " + "; ".join(validation["errors"]))
    template = template_path.read_text(encoding="utf-8")
    policy = model.get("work_package_policy") or {}
    decision = model.get("decision_body") or {}
    replacements = {
        "__COMPANY_NAME__": _escape((model.get("company") or {}).get("name")),
        "__STATS__": _render_stats(model),
        "__DECISION_NAME__": _escape(decision.get("name")),
        "__DECISION_RESPONSIBILITY__": _escape((decision.get("responsibilities") or [""])[0]),
        "__DECISION_OUTPUTS__": "".join(
            f'<span class="chip">{_escape(item)}</span>'
            for item in decision.get("required_outputs") or []
        ),
        "__DEPARTMENTS__": _render_departments(model),
        "__PHASES__": _render_phases(model),
        "__PHASE_DETAILS__": _render_phase_details(model),
        "__CONTRACTS__": _render_contracts(model),
        "__PACKAGE_LIMIT__": _escape(
            f"一个工作包最多 {policy.get('max_concurrent_departments', 3)} 个并行部门、"
            f"{policy.get('max_workers_per_package', 3)} 个基层岗位和 "
            f"{policy.get('manager_agents_per_package', 1)} 个经理 Agent。"
        ),
        "__REWORK_RULE__": _escape(
            f"默认最多返工 {policy.get('default_rework_cycles', 2)} 轮；"
            "仍未通过时按残余风险升级，不能标记为完成。"
        ),
    }
    for marker, value in replacements.items():
        if template.count(marker) != 1:
            raise ValueError(f"架构页模板占位符数量错误: {marker}")
        template = template.replace(marker, value)
    return template


def main() -> int:
    parser = argparse.ArgumentParser(description="生成四层公司架构单页")
    parser.add_argument("--model", default=str(MODEL_PATH))
    parser.add_argument("--template", default=str(TEMPLATE_PATH))
    parser.add_argument("--output", default=str(OUTPUT_PATH))
    parser.add_argument("--check", action="store_true", help="只检查输出是否与模型一致")
    args = parser.parse_args()
    content = render(Path(args.model), Path(args.template))
    output = Path(args.output)
    if args.check:
        current = output.read_text(encoding="utf-8") if output.exists() else ""
        status = "up_to_date" if current == content else "stale"
        print(json.dumps({"status": status, "output": str(output)}, ensure_ascii=False, indent=2))
        return 0 if status == "up_to_date" else 1
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(content, encoding="utf-8")
    print(
        json.dumps(
            {
                "status": "rendered",
                "output": str(output),
                "bytes": len(content.encode("utf-8")),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
