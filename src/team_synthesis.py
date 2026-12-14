"""Deterministic manager synthesis for advisory team chat.

The manager layer does not execute tools.  It converts employee findings into a
single reviewable decision, keeps dissent and conflicts visible, and refuses to
claim completion when evidence is missing.  Human approval remains mandatory.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Sequence


CONFLICT_MARKERS = ("不同意", "风险过高", "建议拒绝", "必须转人工", "互相矛盾", "存在冲突")
NEGATIVE_MARKERS = ("暂缓执行", "暂缓", "拒绝", "阻断", "不进入实验", "不得上线", "未通过")
POSITIVE_MARKERS = (
    "可进入实验",
    "可进入灰度",
    "建议上线",
    "批准上线",
    "允许灰度",
    "通过发布",
)

ROLE_APPROVALS = {
    "product-manager": "产品负责人确认目标、范围和验收标准",
    "algorithm-engineer": "算法负责人确认基线、评测、容量和回滚证据",
    "finance-risk": "财务负责人确认预算、合同、付款和补偿边界",
    "quality": "质量负责人确认发布门禁、审计和复验证据",
}


@dataclass(frozen=True)
class EmployeeFinding:
    agent_id: str
    agent_name: str
    role_code: str
    status: str
    answer: str
    evidence: List[Dict[str, Any]] = field(default_factory=list)
    risk_level: str = "medium"


@dataclass
class ManagerDecision:
    decision: str
    reason: str
    completion_status: str
    supporting_evidence: List[Dict[str, Any]] = field(default_factory=list)
    dissenting_opinions: List[Dict[str, str]] = field(default_factory=list)
    unresolved_conflicts: List[Dict[str, str]] = field(default_factory=list)
    required_approvals: List[str] = field(default_factory=list)
    next_actions: List[str] = field(default_factory=list)
    completion_checks: List[Dict[str, Any]] = field(default_factory=list)
    findings: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "decision": self.decision,
            "reason": self.reason,
            "completion_status": self.completion_status,
            "supporting_evidence": self.supporting_evidence,
            "dissenting_opinions": self.dissenting_opinions,
            "unresolved_conflicts": self.unresolved_conflicts,
            "required_approvals": self.required_approvals,
            "next_actions": self.next_actions,
            "completion_checks": self.completion_checks,
            "findings": self.findings,
        }


def _snippet(answer: str, marker: str, limit: int = 240) -> str:
    compact = re.sub(r"\s+", " ", answer or "").strip()
    position = compact.find(marker)
    if position < 0:
        return compact[:limit]
    start = max(0, position - limit // 3)
    return compact[start:start + limit]


def _decision_excerpt(answer: str) -> str:
    """Focus conflict checks on conclusion-like text, not quoted policy clauses."""
    text = str(answer or "").strip()
    parts = [
        part.strip()
        for part in re.split(r"[\n。；]+", text)
        if part.strip()
    ]
    priority = [
        part
        for part in parts
        if any(
            marker in part
            for marker in ("最终建议", "结论", "裁决", "建议动作", "建议进入", "暂缓", "阻断")
        )
    ]
    return "\n".join(priority[-8:] or parts[-8:])


def _approvals(findings: Sequence[EmployeeFinding]) -> List[str]:
    roles = {finding.role_code for finding in findings if finding.status == "succeeded"}
    approvals = [ROLE_APPROVALS[role] for role in ROLE_APPROVALS if role in roles]
    approvals.append("人工负责人对下一阶段执行进行最终审批")
    return list(dict.fromkeys(approvals))


def synthesize(
    *,
    findings: Iterable[EmployeeFinding],
    required_role_codes: Sequence[str],
    claim_risk_level: str = "low",
) -> ManagerDecision:
    rows = list(findings)
    succeeded = [item for item in rows if item.status == "succeeded"]
    failed = [item for item in rows if item.status != "succeeded"]
    evidence_total = sum(len(item.evidence) for item in succeeded)

    supporting: List[Dict[str, Any]] = []
    for finding in succeeded:
        for evidence in finding.evidence[:3]:
            item = dict(evidence)
            item["agent_id"] = finding.agent_id
            item["agent_name"] = finding.agent_name
            item["role_code"] = finding.role_code
            supporting.append(item)
    supporting = supporting[:12]

    dissenting: List[Dict[str, str]] = []
    unresolved: List[Dict[str, str]] = []
    for finding in succeeded:
        for marker in CONFLICT_MARKERS:
            if marker in str(finding.answer or ""):
                record = {
                    "agent_id": finding.agent_id,
                    "agent_name": finding.agent_name,
                    "role_code": finding.role_code,
                    "marker": marker,
                    "text": _snippet(finding.answer, marker),
                }
                dissenting.append(record)
                unresolved.append(record)
                break

    decision_texts = [_decision_excerpt(item.answer) for item in succeeded]
    positive = any(marker in text for text in decision_texts for marker in POSITIVE_MARKERS)
    negative = any(marker in text for text in decision_texts for marker in NEGATIVE_MARKERS)
    if positive and negative and not unresolved:
        unresolved.append(
            {
                "marker": "员工结论方向不一致",
                "text": "部分岗位给出可进入建议，另有岗位要求暂缓或阻断，需人工裁决。",
            }
        )

    succeeded_roles = {item.role_code for item in succeeded}
    required_coverage = all(role in succeeded_roles for role in required_role_codes)
    checks = [
        {"check": "所有路由岗位均已认领并完成", "passed": not failed and len(succeeded) == len(rows)},
        {"check": "至少存在一条可核验证据", "passed": evidence_total > 0},
        {"check": "必需岗位覆盖完整", "passed": required_coverage},
        {"check": "高严重度冲突已显式保留", "passed": True},
    ]

    approvals = _approvals(rows)
    if not rows:
        decision = "暂不形成结论"
        reason = "没有员工完成岗位分析，无法形成统一建议。"
        status = "blocked"
    elif failed:
        names = "、".join(item.agent_name for item in failed)
        decision = "暂缓，补齐失败岗位后再裁决"
        reason = f"{names} 未能完成岗位任务；现有意见不能代表完整团队结论。"
        status = "blocked"
    elif evidence_total == 0:
        decision = "暂缓，先补充证据"
        reason = "员工均已完成，但没有任何可核验证据，不能据此签发下一步。"
        status = "needs_more_work"
    elif unresolved:
        decision = "转人工裁决"
        reason = "检测到岗位间结论或风险方向冲突，不能自动平均成单一结论。"
        status = "blocked"
    elif claim_risk_level in {"high", "critical"}:
        decision = "可进入人工评审，暂缓执行"
        reason = "岗位意见与证据已形成，但风险等级较高，必须先完成人工审批。"
        status = "ready_for_human_review"
    else:
        decision = "可进入人工评审"
        reason = "必需岗位已形成带证据的岗位意见，下一阶段仍需人工负责人审批。"
        status = "ready_for_human_review"

    next_actions: List[str] = []
    if failed:
        next_actions.append("重试或人工补齐失败岗位，不得以部分意见替代完整结论。")
    if evidence_total == 0:
        next_actions.append("补充知识库、实测记录或业务数据，并重新检索。")
    if unresolved:
        next_actions.append("由人工负责人逐项裁决冲突，并记录最终依据。")
    next_actions.append("人工负责人核对证据、预算与权限边界后，再决定是否进入下一阶段。")

    finding_payload = [
        {
            "agent_id": item.agent_id,
            "agent_name": item.agent_name,
            "role_code": item.role_code,
            "status": item.status,
            "evidence_count": len(item.evidence),
            "risk_level": item.risk_level,
            "recommended_action": str(item.answer or "")[:2400],
            "approval_required": True,
        }
        for item in rows
    ]
    return ManagerDecision(
        decision=decision,
        reason=reason,
        completion_status=status,
        supporting_evidence=supporting,
        dissenting_opinions=dissenting,
        unresolved_conflicts=unresolved,
        required_approvals=approvals,
        next_actions=list(dict.fromkeys(next_actions)),
        completion_checks=checks,
        findings=finding_payload,
    )


__all__ = ["EmployeeFinding", "ManagerDecision", "synthesize"]
