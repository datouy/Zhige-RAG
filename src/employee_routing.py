"""Deterministic hybrid routing for digital-employee team chat.

The router combines three bounded signals before any employee run is created:

1. capability vocabulary and cross-department triggers;
2. sparse character/token vectors over the employee's capability description;
3. employee policy metadata such as status, decision type and action mode.

It intentionally does not call an LLM.  Routing must remain cheap, explainable
and available even when the configured generation backend is offline.  A weak
route returns a clarification request instead of selecting arbitrary employees.
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from src.db.models import SavedAgent


MIN_REQUIRED_SCORE = 3.4
MIN_OPTIONAL_SCORE = 1.0
MIN_ROUTE_CONFIDENCE = 0.58
MAX_ROUTED_AGENTS = 3
GENERIC_INTAKE_DECISION_TYPES = frozenset({"", "business_event"})


def is_generic_intake_decision_type(value: str) -> bool:
    """Return whether a team request is a general intake rather than a scoped task."""
    return str(value or "").strip().lower() in GENERIC_INTAKE_DECISION_TYPES

ROLE_COLLABORATION_ORDER = {
    "product-manager": 0,
    "algorithm-engineer": 1,
    "finance-risk": 2,
    "quality": 3,
}


@dataclass(frozen=True)
class CapabilityConcept:
    label: str
    terms: Tuple[str, ...]


@dataclass(frozen=True)
class RoutingProfile:
    role_code: str
    description: str
    concepts: Tuple[Tuple[str, float], ...]
    positive_examples: Tuple[str, ...] = ()
    negative_examples: Tuple[str, ...] = ()
    required_inputs: Tuple[str, ...] = ()
    cross_department_triggers: Tuple[str, ...] = ()


CONCEPTS: Dict[str, CapabilityConcept] = {
    "product_goal": CapabilityConcept(
        "产品目标与验收",
        (
            "产品", "需求", "目标用户", "用户", "业务目标", "成功指标", "指标",
            "验收标准", "验收", "体验", "方案范围", "范围", "优先级", "反馈",
            "留存", "转化", "停止条件", "客服负担", "客服", "客户成功",
            "客户服务", "客户支持", "服务标准", "重复咨询", "faq", "工单",
            "转人工", "答复", "隐私", "公平性",
        ),
    ),
    "delivery_scope": CapabilityConcept(
        "交付范围与依赖",
        ("开发", "交付", "依赖团队", "非目标", "需求拆解", "上线范围", "客户承诺"),
    ),
    "product_rollout": CapabilityConcept(
        "灰度与产品回滚",
        ("灰度", "流量比例", "分流", "实验", "ab", "a/b", "上线", "发布", "回滚体验"),
    ),
    "algorithm": CapabilityConcept(
        "算法与模型",
        (
            "算法", "模型", "基线", "强基线", "评测", "评估", "推荐", "训练",
            "推理", "召回", "精准", "rag", "检索", "分词", "向量", "embedding",
            "chunk", "重排", "rerank", "查询改写", "标签", "数据泄漏", "漂移",
            "冷启动", "覆盖度", "多样性", "ndcg", "precision", "recall", "f1",
        ),
    ),
    "engineering": CapabilityConcept(
        "工程与容量",
        (
            "开发", "代码", "架构", "接口", "p95", "延迟", "压测", "容量", "监控",
            "告警", "部署", "性能", "版本", "slo", "错误率", "资源成本",
        ),
    ),
    "technical_rollout": CapabilityConcept(
        "技术灰度与回滚",
        ("灰度", "上线", "发布", "ab", "a/b", "回滚", "门禁", "分流", "漂移监测"),
    ),
    "cost": CapabilityConcept(
        "预算与成本",
        (
            "财务", "资金", "支出", "预计支出", "费用", "成本", "预算", "报价", "金额", "估算",
            "测算", "一次性成本", "经常性成本", "全生命周期成本", "资源成本",
            "roi", "毛利", "margin", "收入", "税费假设",
        ),
    ),
    "contract": CapabilityConcept(
        "合同与采购",
        (
            "合同", "付款", "采购", "供应商", "发票", "税费", "违约金", "补偿",
            "合同条款", "续约", "价格调整", "关联交易", "供应商锁定",
        ),
    ),
    "financial_approval": CapabilityConcept(
        "财务审批与权限",
        ("审批", "人工审批", "审批链", "审批权限", "预算审批", "付款审批", "授权", "合规风险"),
    ),
    "quality": CapabilityConcept(
        "质量门禁与审计",
        (
            "质量", "门禁", "审计", "复验", "验收证据", "回滚演练", "发布阻断",
            "容量审计", "隐私", "个人信息", "数据出境", "安全", "合规",
        ),
    ),
    "risk": CapabilityConcept(
        "风险评审",
        ("风险评估", "风险审查", "重大风险", "高风险", "关键风险", "止损"),
    ),
}


PROFILES: Dict[str, RoutingProfile] = {
    "product-manager": RoutingProfile(
        role_code="product-manager",
        description=(
            "产品经理负责目标用户、业务目标、成功指标、需求范围、交付依赖、灰度分流、"
            "停止条件、验收标准和客户体验。跨部门技术或预算事项需要产品岗位定义范围与验收。"
        ),
        concepts=(
            ("product_goal", 4.0),
            ("delivery_scope", 2.2),
            ("product_rollout", 2.4),
            ("risk", 0.9),
        ),
        positive_examples=(
            "定义推荐模型灰度的目标用户、成功指标、停止条件和验收标准",
            "拆解产品需求范围、优先级、用户影响和回滚体验",
        ),
        negative_examples=(
            "只计算供应商合同金额和付款条款",
            "只实现模型训练代码与容量压测",
        ),
        required_inputs=("目标用户与业务目标", "成功指标或验收标准"),
    ),
    "algorithm-engineer": RoutingProfile(
        role_code="algorithm-engineer",
        description=(
            "算法工程师负责算法方案、强基线、数据与标签、离线评测、推荐或 RAG 检索指标、"
            "训练推理、容量压测、P95 延迟、线上实验、监控漂移和技术回滚。"
        ),
        concepts=(
            ("algorithm", 4.2),
            ("engineering", 3.0),
            ("technical_rollout", 1.8),
            ("risk", 0.6),
        ),
        positive_examples=(
            "评估推荐模型 V2 的基线、离线指标、P95 延迟、容量压测和回滚方案",
            "优化 RAG 检索、分词、向量召回、重排和评测指标",
        ),
        negative_examples=(
            "只办理预算审批、采购合同和付款",
            "只定义用户需求和产品验收口径",
        ),
        required_inputs=("目标系统或模型", "现有基线或评测口径"),
    ),
    "finance-risk": RoutingProfile(
        role_code="finance-risk",
        description=(
            "财务风险官负责预算来源、预计支出、一次性与经常性成本、报价、合同、采购、"
            "付款条件、供应商、审批权限、税费、补偿、止损和资金风险。"
        ),
        concepts=(
            ("cost", 4.4),
            ("contract", 4.2),
            ("financial_approval", 2.8),
            ("risk", 0.9),
        ),
        positive_examples=(
            "估算模型研发的预计支出、经常性成本、预算审批和退出成本",
            "审查采购合同、报价、付款条件、供应商锁定和补偿边界",
        ),
        negative_examples=(
            "只设计模型训练特征和召回指标",
            "只定义用户需求范围和灰度体验",
        ),
        required_inputs=("金额或成本口径", "预算、合同或审批边界"),
    ),
    "quality": RoutingProfile(
        role_code="quality",
        description=(
            "质量与风险岗位负责发布门禁、质量证据、容量审计、权限审计、回滚演练、"
            "复验、阻断和验收证据完整性。"
        ),
        concepts=(
            ("quality", 4.5),
            ("technical_rollout", 1.8),
            ("risk", 2.0),
        ),
        positive_examples=(
            "审核灰度发布门禁、容量审计、回滚演练和验收证据",
        ),
        negative_examples=(
            "只计算预算金额或合同报价",
            "只优化分词和向量召回",
        ),
        required_inputs=("验收标准或发布门禁", "待核验的证据包"),
    ),
}


@dataclass
class RoutedEmployee:
    agent: SavedAgent
    score: float
    matches: List[str]
    capability_labels: List[str]
    band: str = "optional"
    exclusion: str = ""


@dataclass
class RoutingPlan:
    primary_agents: List[str] = field(default_factory=list)
    required_agents: List[str] = field(default_factory=list)
    optional_agents: List[str] = field(default_factory=list)
    selected: List[RoutedEmployee] = field(default_factory=list)
    candidates: List[RoutedEmployee] = field(default_factory=list)
    excluded: List[RoutedEmployee] = field(default_factory=list)
    confidence: float = 0.0
    reasons: List[str] = field(default_factory=list)
    missing_information: List[str] = field(default_factory=list)
    clarification_question: str = ""
    needs_clarification: bool = False
    strategy: str = "hybrid_capability_vector"

    def to_dict(self) -> Dict[str, Any]:
        roles = {
            item.agent.id: item.agent.role_code or "general"
            for item in (*self.candidates, *self.excluded, *self.selected)
        }
        return {
            "strategy": self.strategy,
            "primary_agents": [roles.get(item, item) for item in self.primary_agents],
            "required_agents": [roles.get(item, item) for item in self.required_agents],
            "optional_agents": [roles.get(item, item) for item in self.optional_agents],
            "selected_agents": [item.agent.role_code or "general" for item in self.selected],
            "primary_agent_ids": self.primary_agents,
            "required_agent_ids": self.required_agents,
            "optional_agent_ids": self.optional_agents,
            "selected_agent_ids": [item.agent.id for item in self.selected],
            "confidence": round(self.confidence, 3),
            "threshold": MIN_ROUTE_CONFIDENCE,
            "reasons": self.reasons,
            "missing_information": self.missing_information,
            "clarification_question": self.clarification_question,
            "needs_clarification": self.needs_clarification,
            "candidates": [_candidate_payload(item) for item in self.candidates],
            "excluded": [
                {
                    "agent_id": item.agent.id,
                    "agent_name": str(item.agent.name or item.agent.id),
                    "role_code": item.agent.role_code or "general",
                    "reason": item.exclusion,
                }
                for item in self.excluded
            ],
        }


def normalize_query(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def _ascii_term_pattern(term: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", re.IGNORECASE)


def _match_terms(query: str, terms: Sequence[str]) -> List[str]:
    """Match the longest terms first so ``预计支出`` does not also count ``支出``."""
    occupied: List[Tuple[int, int]] = []
    matched: List[str] = []
    for term in sorted({str(item).lower() for item in terms if str(item).strip()}, key=len, reverse=True):
        if term.isascii():
            ranges = [match.span() for match in _ascii_term_pattern(term).finditer(query)]
        else:
            ranges = []
            start = query.find(term)
            while start >= 0:
                ranges.append((start, start + len(term)))
                start = query.find(term, start + len(term))
        for start, end in ranges:
            if any(start < used_end and end > used_start for used_start, used_end in occupied):
                continue
            occupied.append((start, end))
            matched.append(term)
            break
    return matched


def _profile_key(agent: SavedAgent) -> str:
    role = str(agent.role_code or "").lower()
    if role in PROFILES:
        return role
    composite = f"{role} {agent.department or ''} {agent.name or ''}".lower()
    if any(term in composite for term in ("product", "产品", "需求", "运营")):
        return "product-manager"
    if any(term in composite for term in ("algorithm", "模型", "ml", "算法")):
        return "algorithm-engineer"
    if any(term in composite for term in ("finance", "财务", "资金", "预算", "采购")):
        return "finance-risk"
    if any(
        term in composite
        for term in (
            "quality", "质量", "risk", "风险", "qa", "legal", "security",
            "compliance", "privacy", "法务", "合规", "安全", "隐私",
        )
    ):
        return "quality"
    return "general"


def _general_profile(agent: SavedAgent) -> RoutingProfile:
    source = " ".join(
        part
        for part in (agent.name, agent.department, agent.instructions, agent.scope_json)
        if part
    ).lower()
    return RoutingProfile(
        role_code=str(agent.role_code or "general"),
        description=source[:1200],
        concepts=(),
        positive_examples=(source[:800],),
        required_inputs=("业务目标", "期望输出与验收标准"),
    )


def _profile_for_agent(agent: SavedAgent, profile: RoutingProfile) -> RoutingProfile:
    """Overlay role-file routing metadata persisted in ``scope_json``."""
    try:
        scope = json.loads(agent.scope_json or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        scope = {}
    routing = scope.get("routing") if isinstance(scope, dict) else None
    if not isinstance(routing, dict):
        return profile
    description = str(routing.get("capability_description") or profile.description).strip()
    triggers = tuple(
        str(item).strip()
        for item in routing.get("cross_department_triggers") or []
        if str(item).strip()
    )
    if triggers:
        description += "；跨部门触发词：" + "、".join(triggers)
    return replace(
        profile,
        description=description,
        positive_examples=tuple(
            str(item).strip()
            for item in routing.get("positive_examples") or profile.positive_examples
            if str(item).strip()
        ),
        negative_examples=tuple(
            str(item).strip()
            for item in routing.get("negative_examples") or profile.negative_examples
            if str(item).strip()
        ),
        required_inputs=tuple(
            str(item).strip()
            for item in routing.get("required_inputs") or profile.required_inputs
            if str(item).strip()
        ),
        cross_department_triggers=triggers,
    )


def _semantic_vector(text: str) -> Counter[str]:
    compact = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", text.lower())
    vector: Counter[str] = Counter()
    for token in re.findall(r"[a-z][a-z0-9_-]{1,30}", text.lower()):
        vector[f"t:{token}"] += 1.4
    for size, weight in ((2, 0.45), (3, 0.7)):
        for index in range(max(0, len(compact) - size + 1)):
            vector[f"c{size}:{compact[index:index + size]}"] += weight
    return vector


def _cosine(left: Counter[str], right: Counter[str]) -> float:
    if not left or not right:
        return 0.0
    common = set(left) & set(right)
    numerator = sum(left[key] * right[key] for key in common)
    left_norm = math.sqrt(sum(value * value for value in left.values()))
    right_norm = math.sqrt(sum(value * value for value in right.values()))
    if not left_norm or not right_norm:
        return 0.0
    return numerator / (left_norm * right_norm)


def _policy_exclusion(
    agent: SavedAgent,
    decision_type: str,
    action_mode: str,
    *,
    allow_generic_intake: bool = False,
) -> str:
    try:
        scope = json.loads(agent.scope_json or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        scope = {}
    if not isinstance(scope, dict):
        return ""
    decision_types = [str(item) for item in scope.get("decision_types") or []]
    generic_intake = allow_generic_intake and is_generic_intake_decision_type(decision_type)
    if (
        decision_types
        and decision_type
        and not generic_intake
        and decision_type not in decision_types
    ):
        return f"岗位范围不包含任务类型 {decision_type}"
    action_modes = [str(item) for item in scope.get("allowed_action_modes") or []]
    if action_modes and action_mode and action_mode not in action_modes:
        return f"岗位范围不允许执行方式 {action_mode}"
    return ""


def score_agent(
    agent: SavedAgent,
    query: str,
    *,
    decision_type: str = "",
    action_mode: str = "assisted",
    allow_generic_intake: bool = False,
) -> RoutedEmployee:
    value = normalize_query(query)
    key = _profile_key(agent)
    profile = PROFILES.get(key)
    if profile is None:
        profile = _general_profile(agent)
    else:
        profile = _profile_for_agent(agent, profile)

    matches: List[str] = []
    labels: List[str] = []
    score = 0.0
    for concept_id, weight in profile.concepts:
        concept = CONCEPTS.get(concept_id)
        if concept is None:
            continue
        hits = _match_terms(value, concept.terms)
        if not hits:
            continue
        # Additional terms in one capability increase confidence without letting
        # a long list of near-synonyms dominate several independent work areas.
        concept_score = weight * (1.0 + min(0.5, (len(hits) - 1) * 0.2))
        score += concept_score
        matches.extend(hits)
        labels.append(concept.label)

    if key == "general":
        terms = list(
            dict.fromkeys(
                term
                for term in re.findall(r"[\u4e00-\u9fff]{2,8}|[a-z][a-z0-9_-]{2,30}", profile.description)
                if len(term) >= 2
            )
        )[:80]
        generic_hits = _match_terms(value, terms)
        if generic_hits:
            score += 0.8 * min(3, len(generic_hits))
            matches.extend(generic_hits)
            labels.append("岗位说明相似")

    query_vector = _semantic_vector(value)
    semantic_scores = [
        _cosine(query_vector, _semantic_vector(sample))
        for sample in (profile.description, *profile.positive_examples)
    ]
    semantic_score = max(semantic_scores or [0.0])
    if semantic_score >= 0.14:
        score += min(1.8, semantic_score * 3.2)
        labels.append("能力描述语义相似")

    trigger_hits = _match_terms(value, profile.cross_department_triggers)
    if trigger_hits:
        score += min(1.4, 0.7 * len(trigger_hits))
        matches.extend(trigger_hits)
        labels.append("跨部门触发词")

    exclusion = _policy_exclusion(
        agent,
        decision_type,
        action_mode,
        allow_generic_intake=allow_generic_intake,
    )
    if str(agent.status or "active") != "active":
        exclusion = f"员工状态为 {agent.status or 'unknown'}"
    band = "required" if score >= MIN_REQUIRED_SCORE else "optional"
    return RoutedEmployee(
        agent=agent,
        score=round(score, 3),
        matches=list(dict.fromkeys(matches)),
        capability_labels=list(dict.fromkeys(labels)),
        band=band,
        exclusion=exclusion,
    )


def _candidate_payload(item: RoutedEmployee) -> Dict[str, Any]:
    return {
        "agent_id": item.agent.id,
        "agent_name": str(item.agent.name or item.agent.id),
        "role_code": item.agent.role_code or "general",
        "department": item.agent.department or "",
        "score": item.score,
        "band": item.band,
        "matches": item.matches[:10],
        "capabilities": item.capability_labels[:6],
    }


def _confidence(required: Sequence[RoutedEmployee], optional: Sequence[RoutedEmployee]) -> float:
    if not required:
        top = required[0].score if required else (optional[0].score if optional else 0.0)
        return round(min(0.45, 0.12 + top / 25.0), 3)
    top = required[0].score
    value = 0.55 + min(0.22, top / 55.0)
    value += min(0.08, 0.025 * (len(required) - 1))
    value += min(0.05, 0.015 * len(optional))
    if len(required) > 1:
        value += 0.05
    return round(min(0.98, value), 3)


def _clarification_question(candidates: Sequence[RoutedEmployee]) -> str:
    labels: List[str] = []
    for item in candidates[:3]:
        if item.capability_labels:
            labels.extend(item.capability_labels[:1])
        elif item.agent.department:
            labels.append(str(item.agent.department))
    if len(labels) >= 2:
        return (
            "请先确认这次更像哪一类任务："
            + "、".join(dict.fromkeys(labels))
            + "？只需补充业务目标、涉及系统/模型、金额合同边界或验收标准中的一项。"
        )
    return (
        "还缺少明确的岗位范围。请补充业务目标、涉及的系统/模型、"
        "预算或合同边界、期望验收标准中的任意一项，系统再启动对应员工。"
    )


def route_agents(
    agents: Iterable[SavedAgent],
    query: str,
    *,
    explicit_agent_ids: Optional[Iterable[str]] = None,
    decision_type: str = "business_event",
    action_mode: str = "assisted",
    allow_generic_intake: bool = False,
) -> RoutingPlan:
    """Return a validated, bounded route for the current query."""
    accessible = [agent for agent in agents if str(agent.status or "active") == "active"]
    by_id = {agent.id: agent for agent in accessible}
    requested_ids = list(
        dict.fromkeys(str(item).strip() for item in explicit_agent_ids or [] if str(item).strip())
    )
    if requested_ids:
        selected: List[RoutedEmployee] = []
        excluded: List[RoutedEmployee] = []
        for agent_id in requested_ids:
            agent = by_id.get(agent_id)
            if agent is None:
                continue
            exclusion = _policy_exclusion(
                agent,
                decision_type,
                action_mode,
                allow_generic_intake=allow_generic_intake,
            )
            if exclusion:
                excluded.append(
                    RoutedEmployee(agent, 100.0, ["用户指定"], ["用户指定"], "required", exclusion)
                )
                continue
            selected.append(
                RoutedEmployee(agent, 100.0, ["用户指定"], ["用户指定"], "required")
            )
        selected = selected[:MAX_ROUTED_AGENTS]
        if not selected:
            question = "指定的数字员工不存在、不在岗或超出当前任务权限，请重新选择员工或补充岗位范围。"
            return RoutingPlan(
                excluded=excluded,
                confidence=0.0,
                missing_information=[question],
                clarification_question=question,
                needs_clarification=True,
            )
        ids = [item.agent.id for item in selected]
        return RoutingPlan(
            primary_agents=ids[:1],
            required_agents=ids,
            selected=selected,
            candidates=selected,
            excluded=excluded,
            confidence=1.0,
            reasons=["按用户显式指定的数字员工执行"],
        )

    candidates: List[RoutedEmployee] = []
    excluded: List[RoutedEmployee] = []
    for agent in accessible:
        item = score_agent(
            agent,
            query,
            decision_type=decision_type,
            action_mode=action_mode,
            allow_generic_intake=allow_generic_intake,
        )
        if item.exclusion:
            excluded.append(item)
        elif item.score >= MIN_OPTIONAL_SCORE:
            candidates.append(item)
    candidates.sort(
        key=lambda item: (
            -item.score,
            ROLE_COLLABORATION_ORDER.get(item.agent.role_code or "", 99),
            str(item.agent.name or ""),
        )
    )
    required = [item for item in candidates if item.score >= MIN_REQUIRED_SCORE]
    optional = [item for item in candidates if item.score < MIN_REQUIRED_SCORE]
    confidence = _confidence(required, optional)
    selected = (required + optional)[:MAX_ROUTED_AGENTS] if required else []
    reasons = []
    for item in selected:
        detail = "、".join(item.matches[:6]) or "岗位能力语义"
        capabilities = "、".join(item.capability_labels[:3])
        reasons.append(
            f"{item.agent.name or item.agent.id}：{capabilities or '能力描述相似'}（{detail}）"
        )
    needs_clarification = not required or confidence < MIN_ROUTE_CONFIDENCE
    question = _clarification_question(candidates if candidates else required) if needs_clarification else ""
    missing: List[str] = []
    if needs_clarification:
        missing.append(question)
    return RoutingPlan(
        primary_agents=[required[0].agent.id] if required else [],
        required_agents=[item.agent.id for item in required],
        optional_agents=[item.agent.id for item in optional],
        selected=selected,
        candidates=candidates,
        excluded=excluded,
        confidence=confidence,
        reasons=reasons,
        missing_information=missing,
        clarification_question=question,
        needs_clarification=needs_clarification,
    )


__all__ = [
    "MAX_ROUTED_AGENTS",
    "MIN_ROUTE_CONFIDENCE",
    "ROLE_COLLABORATION_ORDER",
    "RoutingPlan",
    "is_generic_intake_decision_type",
    "route_agents",
    "score_agent",
]
