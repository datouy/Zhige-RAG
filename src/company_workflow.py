"""Four-level company workflow planning for customer tasks.

The workflow is deliberately built from the organization metadata attached to
``SavedAgent.scope_json``.  A customer task enters the decision layer, selected
department executives design the project, middle managers create and review
work packages, and only the assigned workers produce concrete deliverables.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy.orm import Session

from src.company_operating_model import load_company_model
from src.db.models import CollaborationRun, CollaborationTask, SavedAgent, User
from src.employee_routing import MIN_REQUIRED_SCORE, score_agent


COMPANY_TASK_PREFIX = "[[COMPANY_WORKFLOW]]"
MAX_DEPARTMENTS = 3
MAX_REWORK_CYCLES = 2
LEVEL_ORDER = {"decision": 4, "executive": 3, "middle": 2, "worker": 1}
DEPARTMENT_KEYWORDS: Dict[str, Tuple[str, ...]] = {
    "strategy_pmo": ("里程碑", "项目计划", "排期", "关键路径", "跨部门", "治理"),
    "product_customer": (
        "客服", "客户成功", "客户体验", "faq", "工单", "重复咨询", "服务标准",
    ),
    "technology_data": (
        "rag", "模型", "算法", "检索", "向量", "embedding", "外呼", "系统集成",
        "延迟", "性能", "监控", "数据",
    ),
    "delivery_operations": ("上线运营", "服务台", "应急", "告警", "响应时间", "流程落地"),
    "finance_procurement": ("预算", "成本", "采购", "合同", "付款", "报价", "30万"),
    "legal_security": (
        "隐私", "个人信息", "客户信息", "数据出境", "外部模型", "安全", "合规", "审批",
    ),
    "knowledge_quality": ("知识库", "文档", "资料", "知识质量", "评测", "验收证据", "faq质量"),
}


class CompanyWorkflowError(RuntimeError):
    """Raised when a customer task cannot be mapped to the company model."""


@dataclass
class DepartmentAssignment:
    department_code: str
    department_name: str
    executive: SavedAgent
    middle: SavedAgent
    workers: List[SavedAgent]
    score: float

    @property
    def worker(self) -> SavedAgent:
        """Primary worker retained for callers that only need one assignee."""
        return self.workers[0]


@dataclass
class CompanyWorkflowPlan:
    decision_agent: SavedAgent
    lead_executive: SavedAgent
    departments: List[DepartmentAssignment]
    members: List[SavedAgent] = field(default_factory=list)


def _load_scope(agent: SavedAgent) -> Dict[str, Any]:
    try:
        payload = json.loads(agent.scope_json or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def organization(agent: SavedAgent) -> Dict[str, Any]:
    value = _load_scope(agent).get("organization")
    return value if isinstance(value, dict) else {}


def agent_level(agent: SavedAgent) -> str:
    return str(organization(agent).get("level") or "").strip().lower()


def _department_code(agent: SavedAgent) -> str:
    return str(
        organization(agent).get("department_code")
        or agent.department
        or ""
    ).strip()


def _reports_to(agent: SavedAgent) -> str:
    return str(organization(agent).get("reports_to") or "").strip()


def _accessible_active_agents(db: Session, user: User) -> List[SavedAgent]:
    query = db.query(SavedAgent).filter(SavedAgent.status == "active")
    if not getattr(user, "is_admin", False):
        query = query.filter(
            (SavedAgent.user_id == user.id)
            | (SavedAgent.department == (user.department or ""))
        )
    return query.order_by(SavedAgent.updated_at.desc(), SavedAgent.name.asc()).all()


def _role_keyword_bonus(agent: SavedAgent, query: str) -> float:
    value = str(query or "").lower()
    role = f"{agent.name or ''} {agent.role_code or ''} {agent.instructions or ''}".lower()
    role_code = str(agent.role_code or "").lower()
    bonus = 0.0
    if any(term in value for term in ("客服", "客户成功", "faq", "工单", "重复咨询")) and any(
        term in role for term in ("customer-success", "faq", "客户成功", "客服", "faq 专员")
    ):
        bonus += 3.5
    if any(term in value for term in ("客服", "客户成功", "faq", "工单", "重复咨询")):
        bonus += {
            "customer-success-manager": 20.0,
            "faq-specialist": 20.0,
            "customer-success-ops": 18.0,
            "product-manager": 8.0,
        }.get(role_code, 0.0)
    if any(term in value for term in ("rag", "模型", "算法", "检索", "向量", "embedding")):
        bonus += {
            "engineering-manager": 20.0,
            "algorithm-engineer": 22.0,
            "mlops-engineer": 20.0,
            "backend-engineer": 16.0,
            "technology-executive": 20.0,
        }.get(role_code, 0.0)
    if any(term in value for term in ("隐私", "个人信息", "客户信息")) and any(
        term in role for term in ("privacy", "隐私", "personal data")
    ):
        bonus += 3.0
    if "合同" in value and any(term in role for term in ("contract", "合同")):
        bonus += 3.0
    if any(term in value for term in ("安全审阅", "安全风险", "权限安全")) and any(
        term in role for term in ("security", "安全")
    ):
        bonus += 3.0
    return bonus


def _ranked_candidates(
    candidates: Sequence[SavedAgent], query: str
) -> List[Tuple[SavedAgent, float]]:
    value = str(query or "").lower()
    query_terms = {
        term.lower()
        for term in re.findall(r"[\u4e00-\u9fff]{2,6}|[a-z][a-z0-9_-]{2,30}", value)
    }
    ranked = [
        (
            agent,
            score_agent(agent, query, allow_generic_intake=True).score
            + _role_keyword_bonus(agent, query)
            + min(
                2.0,
                0.35
                * sum(
                    1
                    for term in query_terms
                    if term in f"{agent.name or ''} {agent.role_code or ''} {agent.instructions or ''}".lower()
                ),
            ),
        )
        for agent in candidates
    ]
    ranked.sort(key=lambda item: (-item[1], str(item[0].name or "")))
    return ranked


def _best(candidates: Sequence[SavedAgent], query: str) -> Optional[Tuple[SavedAgent, float]]:
    ranked = _ranked_candidates(candidates, query)
    return ranked[0] if ranked else None


def _additional_workers(
    candidates: Sequence[SavedAgent], query: str, primary: SavedAgent, limit: int
) -> List[SavedAgent]:
    """Select at most ``limit`` relevant workers for a shared work package.

    The primary routed worker is always retained. Additional workers must show
    independent capability evidence instead of being added just to fill a
    quota; a department with one employee therefore keeps a one-node chain.
    """
    if limit <= 1 or len(candidates) <= 1:
        return []
    value = str(query or "").lower()
    query_terms = {
        term.lower()
        for term in re.findall(r"[\u4e00-\u9fff]{2,6}|[a-z][a-z0-9_-]{2,30}", value)
    }
    selected: List[SavedAgent] = []
    for agent in candidates:
        if agent.id == primary.id or len(selected) >= limit - 1:
            continue
        base_score = score_agent(agent, query, allow_generic_intake=True).score
        role_bonus = min(4.0, _role_keyword_bonus(agent, query))
        term_overlap = min(
            2.0,
            0.4
            * sum(
                1
                for term in query_terms
                if term in f"{agent.name or ''} {agent.role_code or ''} {agent.instructions or ''}".lower()
            ),
        )
        if base_score + role_bonus + term_overlap >= MIN_REQUIRED_SCORE:
            selected.append(agent)
    return selected


def department_keyword_score(department_code: str, query: str) -> float:
    value = str(query or "").lower()
    hits = {
        term
        for term in DEPARTMENT_KEYWORDS.get(department_code, ())
        if term.lower() in value
    }
    return min(20.0, len(hits) * 2.5)


def mandatory_departments(query: str) -> List[str]:
    """Return departments that must participate because of explicit risk intent."""
    value = str(query or "").lower()
    selected: List[str] = []
    if any(term in value for term in ("客服", "客户成功", "faq", "工单", "重复咨询")):
        selected.append("product_customer")
    if any(
        term in value
        for term in ("rag", "模型", "算法", "检索", "向量", "embedding", "系统集成")
    ):
        selected.append("technology_data")
    if any(
        term in value
        for term in ("隐私", "个人信息", "客户信息", "数据出境", "外部模型", "安全合规")
    ):
        selected.append("legal_security")
    return selected


def build_company_workflow_plan(
    db: Session,
    user: User,
    query: str,
) -> CompanyWorkflowPlan:
    model = load_company_model()
    package_policy = model.get("work_package_policy") or {}
    max_workers = max(
        1, min(MAX_DEPARTMENTS, int(package_policy.get("max_workers_per_package") or 1))
    )
    agents = _accessible_active_agents(db, user)

    decision = next((agent for agent in agents if agent_level(agent) == "decision"), None)
    if decision is None:
        raise CompanyWorkflowError("当前没有在岗的决策层 Agent")

    by_department: Dict[str, Dict[str, List[SavedAgent]]] = {}
    for agent in agents:
        level = agent_level(agent)
        department = _department_code(agent)
        if level not in {"executive", "middle", "worker"} or not department:
            continue
        by_department.setdefault(department, {}).setdefault(level, []).append(agent)

    ranked_departments: List[Tuple[float, str]] = []
    for department, levels in by_department.items():
        best_score = max(
            (
                score_agent(agent, query, allow_generic_intake=True).score
                for members in levels.values()
                for agent in members
            ),
            default=0.0,
        )
        keyword_score = department_keyword_score(department, query)
        total_score = best_score + keyword_score
        # Generic intake scoring gives almost every role a small baseline.
        # A department only becomes a collaborating responsibility when it
        # clears the routing threshold; explicit risk intents are added below
        # through ``mandatory_departments`` regardless of that threshold.
        if total_score >= MIN_REQUIRED_SCORE:
            ranked_departments.append((total_score, department))
    ranked_departments.sort(reverse=True)

    score_by_department = {
        department: department_score
        for department_score, department in ranked_departments
    }
    selected_departments = [
        department
        for department in mandatory_departments(query)
        if department in by_department
    ]
    for _department_score, department in ranked_departments:
        if len(selected_departments) >= MAX_DEPARTMENTS:
            break
        if department not in selected_departments:
            selected_departments.append(department)

    assignments: List[DepartmentAssignment] = []
    for department in selected_departments[:MAX_DEPARTMENTS]:
        department_score = score_by_department.get(department, 0.0)
        levels = by_department.get(department) or {}
        executive_best = _best(levels.get("executive") or [], query)
        if executive_best is None:
            continue
        executive, exec_score = executive_best
        middle_candidates = [
            agent
            for agent in levels.get("middle") or []
            if _reports_to(agent) == str(executive.role_code or "")
        ] or (levels.get("middle") or [])
        middle_best = _best(middle_candidates, query)
        if middle_best is None:
            continue
        middle, middle_score = middle_best
        worker_candidates = [
            agent
            for agent in levels.get("worker") or []
            if _reports_to(agent) == str(middle.role_code or "")
        ] or (levels.get("worker") or [])
        ranked_workers = _ranked_candidates(worker_candidates, query)
        if not ranked_workers:
            continue
        worker, worker_score = ranked_workers[0]
        workers = [worker]
        workers.extend(_additional_workers(worker_candidates, query, worker, max_workers))
        # Preserve the routing order so the primary worker stays first in the
        # work package and in the persisted hierarchy snapshot.
        workers = list({item.id: item for item in workers}.values())
        department_model = next(
            (
                item
                for item in model.get("departments") or []
                if str(item.get("code") or "") == department
            ),
            {},
        )
        assignments.append(
            DepartmentAssignment(
                department_code=department,
                department_name=str(department_model.get("name") or department),
                executive=executive,
                middle=middle,
                workers=workers,
                score=max(department_score, exec_score, middle_score, worker_score),
            )
        )

    if not assignments:
        raise CompanyWorkflowError(
            "无法从甲方任务稳定映射出完整的高层、中层和基层责任链"
        )

    lead_executive = max(
        assignments,
        key=lambda item: score_agent(item.executive, query, allow_generic_intake=True).score,
    ).executive
    members = [decision, lead_executive]
    for item in assignments:
        members.extend([item.executive, item.middle, *item.workers])
    unique_members = list({agent.id: agent for agent in members}.values())
    return CompanyWorkflowPlan(
        decision_agent=decision,
        lead_executive=lead_executive,
        departments=assignments,
        members=unique_members,
    )


def _decision_types(agent: SavedAgent) -> List[str]:
    values = _load_scope(agent).get("decision_types") or []
    if isinstance(values, str):
        values = [values]
    return [str(item).strip() for item in values if str(item).strip()]


TASK_TYPE_PREFERENCES = {
    "D1": ("company_task_intake", "business_event"),
    "D2": ("intent_and_risk_analysis", "risk_review", "business_event"),
    "D3": ("responsibility_decision", "work_package_split", "business_event"),
    "E1": ("project_analysis", "product_strategy", "customer_outcome", "business_event"),
    "E2": ("project_charter", "portfolio_priority", "business_event"),
    "P1": ("work_breakdown", "task_assignment", "business_event"),
    "W1": ("work_execution", "business_event"),
    "M1": ("quality_acceptance", "quality_review", "business_event"),
    "W2": ("rework", "work_execution", "business_event"),
    "E3": ("executive_brief", "business_event"),
}


def task_decision_type(agent: SavedAgent, stage: str) -> str:
    allowed = _decision_types(agent)
    for candidate in TASK_TYPE_PREFERENCES.get(stage, ()):
        if candidate in allowed:
            return candidate
    return allowed[0] if allowed else "business_event"


def encode_task_instruction(metadata: Dict[str, Any], instruction: str) -> str:
    return f"{COMPANY_TASK_PREFIX}{json.dumps(metadata, ensure_ascii=False, separators=(',', ':'))}\n{instruction.strip()}"


def parse_task_instruction(task_text: str) -> Tuple[Dict[str, Any], str]:
    value = str(task_text or "")
    if not value.startswith(COMPANY_TASK_PREFIX):
        return {}, value
    first, separator, rest = value.partition("\n")
    try:
        metadata = json.loads(first[len(COMPANY_TASK_PREFIX) :])
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}, value
    return (metadata if isinstance(metadata, dict) else {}), rest.strip()


def review_rejected(answer: str) -> bool:
    match = re.search(r"验收结论\s*[:：]\s*(通过|打回|不通过|驳回)", str(answer or ""))
    if match:
        return match.group(1) != "通过"
    return any(marker in str(answer or "") for marker in ("建议打回", "验收不通过", "需要返工"))


def _stage_instruction(
    stage: str,
    assignment: DepartmentAssignment,
    plan: Optional[CompanyWorkflowPlan] = None,
    *,
    worker: Optional[SavedAgent] = None,
) -> str:
    department_list = "、".join(
        f"{item.department_name}（{item.department_code}）"
        for item in (plan.departments if plan is not None else [])
    )
    if stage == "D1":
        return (
            "受理甲方原始任务。复述请求，并区分显性要求、隐含意图、已知约束、"
            "缺失信息和是否需要先向客户澄清。不得开始具体部门方案。"
        )
    if stage == "D2":
        return (
            "基于受理结果，分析甲方真实意图、业务目标、时间与预算约束、质量口径、"
            "隐私安全边界、主要风险和必须人工审批的事项。"
        )
    if stage == "D3":
        return (
            f"作出公司级决策：从候选责任链 {department_list} 中确认主责部门、协同部门、"
            "工作方式、批次、成功指标、升级路径和人工审批边界，并下达项目章程编制要求。"
        )
    if stage == "E1":
        return (
            f"作为{assignment.department_name}高层领导，依据本部门知识库分析甲方意图和本部门职责，"
            "给出目标、核心方案、输入资料、依赖、风险、证据和需要中层落实的工作边界。"
        )
    if stage == "E2":
        return (
            "作为主责高层领导，综合各部门高层意见，形成项目核心设计：范围、非目标、交付物、"
            "里程碑、验收指标、资源、依赖、风险和人工审批矩阵。"
        )
    if stage == "P1":
        return (
            f"作为{assignment.department_name}中层领导，把项目章程拆成岗位任务包。明确基层岗位、"
            "任务、资料范围、工具、必需输出、证据规则、禁止事项、截止时间和验收清单。"
        )
    if stage == "W1":
        assigned_worker = worker or assignment.worker
        return (
            f"作为{assigned_worker.name}基层员工，完成中层派发的具体岗位工作。输出必须包含结论、"
            "关键事实引用、假设、缺料、风险、未验证项和需要人工审批或升级的事项。"
        )
    if stage == "M1":
        return (
            f"作为{assignment.middle.name}中层领导，逐项验收基层产出。首行必须明确写"
            "『验收结论：通过』或『验收结论：打回』。若打回，逐条列出不合格项、必须修正内容、"
            "期限和返工轮次；不得放宽高层验收标准。"
        )
    if stage == "W2":
        assigned_worker = worker or assignment.worker
        return (
            f"作为{assigned_worker.name}基层员工，按中层验收意见逐条返工。提交修改稿、"
            "修改前后差异、证据和仍未解决的问题，不得覆盖上一版审计记录。"
        )
    if stage == "E3":
        return (
            "作为主责高层领导，汇总已验收产出和中层验收记录，向决策层与甲方形成最终简报："
            "完成项、业务结果、证据、成本、残余风险、分歧、未验证项、审批事项和建议下一步。"
        )
    raise CompanyWorkflowError(f"未知公司工作流阶段: {stage}")


def _add_task(
    db: Session,
    *,
    run_id: str,
    position: int,
    agent: SavedAgent,
    stage: str,
    dependencies: Sequence[int],
    metadata: Dict[str, Any],
    instruction: str,
) -> CollaborationTask:
    payload = {
        "workflow": "company_hierarchy",
        "stage": stage,
        "level": agent_level(agent),
        "decision_type": task_decision_type(agent, stage),
        **metadata,
    }
    task = CollaborationTask(
        run_id=run_id,
        position=position,
        agent_id=agent.id,
        task=encode_task_instruction(payload, instruction),
        dependencies_json=json.dumps(list(dependencies)),
        status="ready" if not dependencies else "pending",
        max_attempts=MAX_REWORK_CYCLES + 1,
    )
    db.add(task)
    return task


def create_company_workflow_run(
    db: Session,
    *,
    user: User,
    title: str,
    question: str,
    event_summary: str = "",
    risk_level: str = "medium",
    source_event_id: Optional[str] = None,
    requires_approval: bool = True,
) -> CollaborationRun:
    plan = build_company_workflow_plan(db, user, question)
    run = CollaborationRun(
        user_id=user.id,
        assigned_to=user.id,
        title=(title or question[:80] or "甲方公司项目").strip()[:200],
        question=question.strip(),
        event_summary=event_summary.strip(),
        decision_type="company_task_intake",
        risk_level=(risk_level or "medium").strip().lower(),
        action_mode="assisted",
        source_channel="decision_collaboration",
        source_event_id=(source_event_id or "").strip()[:128] or None,
        status="pending",
        stage="company_queued",
        progress=0.0,
        employee_ids_json=json.dumps([agent.id for agent in plan.members]),
        input_json="{}",
    )
    db.add(run)
    db.flush()

    positions: Dict[str, Any] = {}
    next_position = 0
    sequential_dependencies: List[int] = []
    for stage in ("D1", "D2", "D3"):
        metadata = {
            "department_code": "strategy_pmo",
            "department_name": "战略与项目管理部",
        }
        task = _add_task(
            db,
            run_id=run.id,
            position=next_position,
            agent=plan.decision_agent,
            stage=stage,
            dependencies=sequential_dependencies,
            metadata=metadata,
            instruction=_stage_instruction(stage, plan.departments[0], plan),
        )
        positions[stage] = task.position
        sequential_dependencies = [next_position]
        next_position += 1

    executive_positions: List[int] = []
    department_positions: Dict[str, Dict[str, Any]] = {}
    for assignment in plan.departments:
        task = _add_task(
            db,
            run_id=run.id,
            position=next_position,
            agent=assignment.executive,
            stage="E1",
            dependencies=[positions["D3"]],
            metadata={
                "department_code": assignment.department_code,
                "department_name": assignment.department_name,
                "middle_agent_id": assignment.middle.id,
                "worker_agent_id": assignment.worker.id,
                "worker_agent_ids": [worker.id for worker in assignment.workers],
                "worker_names": [worker.name for worker in assignment.workers],
            },
            instruction=_stage_instruction("E1", assignment, plan),
        )
        executive_positions.append(task.position)
        department_positions.setdefault(assignment.department_code, {})["E1"] = task.position
        next_position += 1

    design_task = _add_task(
        db,
        run_id=run.id,
        position=next_position,
        agent=plan.lead_executive,
        stage="E2",
        dependencies=executive_positions,
        metadata={
            "department_code": _department_code(plan.lead_executive),
            "department_name": organization(plan.lead_executive).get("department_name"),
            "departments": [item.department_code for item in plan.departments],
        },
        instruction=_stage_instruction("E2", plan.departments[0], plan),
    )
    positions["E2"] = design_task.position
    next_position += 1

    review_positions: List[int] = []
    for assignment in plan.departments:
        department = assignment.department_code
        worker_ids = [worker.id for worker in assignment.workers]
        worker_names = [worker.name for worker in assignment.workers]
        package = _add_task(
            db,
            run_id=run.id,
            position=next_position,
            agent=assignment.middle,
            stage="P1",
            dependencies=[positions["E2"]],
            metadata={
                "department_code": department,
                "department_name": assignment.department_name,
                "worker_agent_id": assignment.worker.id,
                "worker_agent_ids": worker_ids,
                "worker_names": worker_names,
            },
            instruction=_stage_instruction("P1", assignment, plan),
        )
        department_positions[department]["P1"] = package.position
        next_position += 1

        work_positions: List[int] = []
        for worker in assignment.workers:
            work = _add_task(
                db,
                run_id=run.id,
                position=next_position,
                agent=worker,
                stage="W1",
                dependencies=[package.position],
                metadata={
                    "department_code": department,
                    "department_name": assignment.department_name,
                    "middle_agent_id": assignment.middle.id,
                    "worker_agent_id": worker.id,
                    "worker_agent_ids": worker_ids,
                    "worker_names": worker_names,
                    "cycle": 0,
                },
                instruction=_stage_instruction("W1", assignment, plan, worker=worker),
            )
            work_positions.append(work.position)
            next_position += 1
        department_positions[department]["W1"] = work_positions

        review = _add_task(
            db,
            run_id=run.id,
            position=next_position,
            agent=assignment.middle,
            stage="M1",
            dependencies=work_positions,
            metadata={
                "department_code": department,
                "department_name": assignment.department_name,
                "worker_agent_id": assignment.worker.id,
                "worker_agent_ids": worker_ids,
                "worker_names": worker_names,
                "cycle": 0,
            },
            instruction=_stage_instruction("M1", assignment, plan),
        )
        department_positions[department]["review"] = review.position
        review_positions.append(review.position)
        next_position += 1

    lead_assignment = next(
        assignment
        for assignment in plan.departments
        if assignment.executive.id == plan.lead_executive.id
    )
    report = _add_task(
        db,
        run_id=run.id,
        position=next_position,
        agent=plan.lead_executive,
        stage="E3",
        dependencies=review_positions,
        metadata={
            "department_code": lead_assignment.department_code,
            "department_name": lead_assignment.department_name,
            "report_position": next_position,
        },
        instruction=_stage_instruction("E3", lead_assignment, plan),
    )
    report_position = report.position

    run.input_json = json.dumps(
        {
            "workflow_mode": "company_hierarchy",
            "requires_approval": bool(requires_approval),
            "report_position": report_position,
            "decision_agent_id": plan.decision_agent.id,
            "lead_executive_id": plan.lead_executive.id,
            "departments": [
                {
                    "department_code": item.department_code,
                    "code": item.department_code,
                    "name": item.department_name,
                    "score": round(item.score, 3),
                    "executive_id": item.executive.id,
                    "executive_name": item.executive.name,
                    "middle_id": item.middle.id,
                    "middle_name": item.middle.name,
                    "worker_id": item.worker.id,
                    "worker_name": item.worker.name,
                    "workers": [
                        {"id": worker.id, "name": worker.name, "role_code": worker.role_code}
                        for worker in item.workers
                    ],
                    "positions": department_positions.get(item.department_code, {}),
                }
                for item in plan.departments
            ],
        },
        ensure_ascii=False,
    )
    db.commit()
    db.refresh(run)
    return run


def create_company_rework_task(
    db: Session,
    *,
    run: CollaborationRun,
    review_task: CollaborationTask,
    tasks: Sequence[CollaborationTask],
) -> Optional[CollaborationTask]:
    metadata, _instruction = parse_task_instruction(review_task.task)
    if metadata.get("stage") != "M1" or not review_rejected(review_task.output_text or ""):
        return None
    cycle = int(metadata.get("cycle") or 0)
    if cycle >= MAX_REWORK_CYCLES:
        return None
    manager_id = review_task.agent_id
    manager = db.query(SavedAgent).filter(SavedAgent.id == manager_id).first()
    if manager is None:
        return None

    worker_ids = [
        str(item)
        for item in (metadata.get("worker_agent_ids") or [metadata.get("worker_agent_id")])
        if str(item or "").strip()
    ]
    workers_by_id = {
        worker.id: worker
        for worker in db.query(SavedAgent).filter(SavedAgent.id.in_(worker_ids)).all()
    } if worker_ids else {}
    workers = [workers_by_id[worker_id] for worker_id in dict.fromkeys(worker_ids) if worker_id in workers_by_id]
    if not workers:
        return None

    department = str(metadata.get("department_code") or _department_code(workers[0]))
    department_name = str(metadata.get("department_name") or department)
    next_cycle = cycle + 1
    assignment = DepartmentAssignment(
        department_code=department,
        department_name=department_name,
        # W2/M1 prompts only use the worker and middle manager. E-level
        # responsibilities were already completed by their own DAG nodes.
        executive=manager,
        middle=manager,
        workers=workers,
        score=0.0,
    )

    max_position = max(int(task.position) for task in tasks) + 1
    rework_positions: List[int] = []
    reworked_workers: List[SavedAgent] = []
    all_worker_ids = [worker.id for worker in workers]
    all_worker_names = [worker.name for worker in workers]
    for worker in workers:
        position = max_position + len(rework_positions)
        rework = _add_task(
            db,
            run_id=run.id,
            position=position,
            agent=worker,
            stage="W2",
            dependencies=[review_task.position],
            metadata={
                "department_code": department,
                "department_name": department_name,
                "middle_agent_id": manager.id,
                "worker_agent_id": worker.id,
                "worker_agent_ids": all_worker_ids,
                "worker_names": all_worker_names,
                "cycle": next_cycle,
                "rework_from_review": review_task.id,
            },
            instruction=(
                f"{_stage_instruction('W2', assignment, plan=None, worker=worker)}\n\n"
                "中层验收意见如下；必须逐条回应，不得跳过：\n"
                f"{review_task.output_text[:12000]}"
            ),
        )
        db.add(rework)
        rework_positions.append(position)
        reworked_workers.append(worker)

    review_position = max_position + len(reworked_workers)
    review = _add_task(
        db,
        run_id=run.id,
        position=review_position,
        agent=manager,
        stage="M1",
        dependencies=rework_positions,
        metadata={
            "department_code": department,
            "department_name": department_name,
            "worker_agent_id": reworked_workers[0].id,
            "worker_agent_ids": all_worker_ids,
            "worker_names": all_worker_names,
            "cycle": next_cycle,
            "rework_from_review": review_task.id,
        },
        instruction=_stage_instruction("M1", assignment, plan=None),
    )
    db.add(review)
    db.flush()

    input_cfg = json.loads(run.input_json or "{}")
    report_position = int(input_cfg.get("report_position") or -1)
    report_task = next(
        (task for task in tasks if int(task.position) == report_position),
        None,
    )
    if report_task is not None:
        dependencies = json.loads(report_task.dependencies_json or "[]")
        dependencies = [review.position if int(item) == int(review_task.position) else int(item) for item in dependencies]
        report_task.dependencies_json = json.dumps(dependencies)
    return review


def company_task_display(task_text: str) -> Tuple[Dict[str, Any], str]:
    return parse_task_instruction(task_text)


__all__ = [
    "COMPANY_TASK_PREFIX",
    "CompanyWorkflowError",
    "CompanyWorkflowPlan",
    "DepartmentAssignment",
    "agent_level",
    "build_company_workflow_plan",
    "company_task_display",
    "create_company_rework_task",
    "create_company_workflow_run",
    "encode_task_instruction",
    "organization",
    "parse_task_instruction",
    "review_rejected",
    "task_decision_type",
]
