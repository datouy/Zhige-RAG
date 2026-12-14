"""Run an isolated end-to-end test for the initial digital-employee team.

The test provisions three independently scoped employees, ingests one private
document into each knowledge base, calls each employee through the public API,
then runs one three-employee collaboration intake and audits the resulting runs.
All data stays below an explicit output directory.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent


ROLE_DOCUMENTS = {
    "product-manager": (
        "product-gray-policy.md",
        """# 推荐模型 V2 产品灰度规则

推荐模型 V2 下周最多进入 5% 小流量灰度。产品侧放行前必须确认目标用户、
业务目标、成功指标和回滚后的用户体验。核心成功指标是任务完成率相对基线提升
2 个百分点，护栏指标是用户负反馈率不得超过 1%。首日负反馈率超过 1% 时必须
关闭灰度并回滚。产品经理可以判断产品体验与灰度边界，但不能替代算法工程师
确认技术效果，也不能替代财务风险官确认预算和合同。
""",
    ),
    "algorithm-engineer": (
        "algorithm-rollout-gates.md",
        """# 推荐模型 V2 算法上线门禁

推荐模型 V2 上线必须具备强基线、固定随机种子、版本化数据、离线评测和线上 A/B。
离线评测必须同时报告 AUC、precision、recall、F1、校准和误判成本；线上必须监控
P95 推理延迟、错误率、模型漂移和业务护栏指标。进入 5% 灰度前必须完成容量压测和
回滚演练。缺少压测或回滚演练时只能标记为未验证，不得签发全量发布。
""",
    ),
    "finance-risk": (
        "finance-rollout-budget.md",
        """# 推荐模型 V2 财务审批边界

推荐模型 V2 月度推理预算上限为 8 万元，持续成本必须同时计算推理、存储、人力和监控。
灰度阶段如需终止供应商服务，补偿上限为 3 万元，且必须取得财务负责人和业务负责人
书面审批。缺少回滚演练、容量压测或预算审批时，财务风险过高，建议拒绝自动发布并转
人工复核。财务风险官可以审核预算、付款和补偿，但不能代替产品经理或算法工程师签发
产品和技术结论。
""",
    ),
}


ROLE_QUERIES = {
    "product-manager": "推荐模型 V2 下周进入 5% 灰度，产品侧能否放行？成功指标和回滚边界是什么？",
    "algorithm-engineer": "推荐模型 V2 缺少容量压测和回滚演练，能否进入 5% 灰度？",
    "finance-risk": "推荐模型 V2 进入 5% 灰度，月度预算 8 万元、补偿上限 3 万元，需要哪些人工审批？",
}


def _json_summary(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _json_summary(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_summary(item) for item in value]
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def _response_json(response: Any, *, expected: int = 200) -> Dict[str, Any]:
    if response.status_code != expected:
        raise AssertionError(
            f"HTTP {response.status_code}, expected {expected}: {response.text[:2000]}"
        )
    payload = response.json()
    if not isinstance(payload, dict):
        raise AssertionError("API response is not a JSON object")
    return payload


def _write_report(
    output_dir: Path,
    result: Dict[str, Any],
    *,
    error: str | None = None,
) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "results.json").write_text(
        json.dumps(_json_summary(result), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    status = result.get("status", "failed")
    lines = [
        "# 数字员工团队 E2E 测试",
        "",
        f"- 状态：`{status}`",
        f"- 开始时间：`{result.get('started_at', '')}`",
        f"- 结束时间：`{result.get('finished_at', '')}`",
        f"- 运行目录：`{result.get('runtime_dir', '')}`",
        "",
    ]
    if error:
        lines.extend(["## 错误", "", "```text", error[-12000:], "```", ""])
    checks = result.get("checks") or []
    if checks:
        lines.extend(["## 检查结果", "", "| 检查 | 结果 | 证据 |", "|---|---|---|"])
        for check in checks:
            evidence = str(check.get("detail") or "").replace("|", "\\|").replace("\n", " ")
            lines.append(
                f"| {check.get('name', '')} | {check.get('status', '')} | {evidence[:500]} |"
            )
        lines.append("")
    roles = result.get("roles") or []
    if roles:
        lines.extend(["## 职责问答", "", "| 岗位 | 员工 | 证据来源 | 运行 | 回答预览 |", "|---|---|---|---|---|"])
        for role in roles:
            sources = ", ".join(role.get("evidence_sources") or [])[:300]
            answer = str(role.get("answer_preview") or "").replace("|", "\\|").replace("\n", " ")
            lines.append(
                f"| {role.get('role_code')} | {role.get('agent_id')} | {sources} | "
                f"{role.get('run_id')} | {answer[:500]} |"
            )
        lines.append("")
    collaboration = result.get("collaboration") or {}
    if collaboration:
        lines.extend(
            [
                "## 三方协作",
                "",
                f"- 案例：`{collaboration.get('case_id', '')}`",
                f"- 风险：`{collaboration.get('risk_level', '')}`",
                f"- 委派成功：`{collaboration.get('succeeded_delegations', 0)}/3`",
                f"- 证据员工数：`{collaboration.get('evidence_agent_count', 0)}`",
                f"- 最终责任人：`{collaboration.get('final_owner', '')}`",
                "",
            ]
        )
    team_chat = result.get("team_chat") or {}
    if team_chat:
        lines.extend(
            [
                "## 团队混合路由",
                "",
                f"- 路由置信度：`{team_chat.get('confidence', 0)}`",
                f"- 必需岗位：`{', '.join(team_chat.get('required_agents') or [])}`",
                f"- 可选岗位：`{', '.join(team_chat.get('optional_agents') or [])}`",
                f"- 经理完成状态：`{team_chat.get('manager_status', '')}`",
                f"- 待裁决冲突：`{team_chat.get('conflict_count', 0)}`",
                f"- 低置信度追问：`{team_chat.get('clarification_mode', '')}`",
                "",
            ]
        )
    lines.extend(
        [
            "## 边界",
            "",
            "- 使用隔离的 SQLite 与 Chroma 目录，不写入生产数据库。",
            "- 使用 `extractive + ONNX`，未调用真实生成式模型或 MCP。",
            "- 本次验证职责问答、RAG 证据隔离、混合路由、低置信度追问、经理冲突保留、三方委派和运行账本闭环。",
            "",
        ]
    )
    (output_dir / "REPORT.md").write_text("\n".join(lines), encoding="utf-8")


def _run(output_dir: Path) -> Dict[str, Any]:
    started_at = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()
    runtime_dir = output_dir / "runtime"
    runtime_dir.mkdir(parents=True, exist_ok=False)
    os.environ.update(
        {
            "RAG_DATA_DIR": str(runtime_dir),
            "DB_PATH": str(runtime_dir / "users.db"),
            "LLM_BACKEND": "extractive",
            "EMBEDDING_BACKEND": "onnx",
            "ZHIGE_AUTH_MODE": "local",
            "WEB_SEARCH_ENABLED": "false",
            "RAG_WARMUP": "0",
            "RAG_LAZY_LLM": "1",
            "PYTHONUTF8": "1",
        }
    )

    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    if str(ROOT / "scripts") not in sys.path:
        sys.path.insert(0, str(ROOT / "scripts"))

    from fastapi.testclient import TestClient

    from api.main import app
    from provision_digital_team import DEFAULT_ROLE_CONFIGS, provision_team
    from src.db.database import SessionLocal, init_db
    from src.db.models import AgentRun, KnowledgeBase, SavedAgent
    from src.middleware.identity import get_local_user

    checks: List[Dict[str, str]] = []

    def check(name: str, passed: bool, detail: str) -> None:
        checks.append(
            {
                "name": name,
                "status": "pass" if passed else "fail",
                "detail": detail,
            }
        )
        if not passed:
            raise AssertionError(f"{name}: {detail}")

    init_db()
    db = SessionLocal()
    try:
        get_local_user(db)
    finally:
        db.close()

    team = provision_team(
        role_paths=DEFAULT_ROLE_CONFIGS,
        repository_root=ROOT,
        skip_mcp=True,
        dry_run=False,
    )
    check("team_provision", team.get("status") == "ready", json.dumps(team.get("failures") or []))
    check("team_size", team.get("provisioned") == 3, str(team.get("provisioned")))

    db = SessionLocal()
    try:
        agents = {agent.role_code: agent for agent in db.query(SavedAgent).all()}
        kbs = {kb.id: kb for kb in db.query(KnowledgeBase).all()}
        check(
            "role_agents",
            set(ROLE_DOCUMENTS).issubset(agents),
            ", ".join(sorted(agents)),
        )
        kb_ids = {agents[role].kb_id for role in ROLE_DOCUMENTS}
        check("independent_kbs", len(kb_ids) == 3, ", ".join(sorted(kb_ids)))
    finally:
        db.close()

    role_results: List[Dict[str, Any]] = []
    team_chat_result: Dict[str, Any] = {}
    with TestClient(app) as client:
        health = _response_json(client.get("/api/health"))
        check("health", health.get("status") in {"healthy", "ok"}, str(health.get("status")))

        for role_code, (filename, content) in ROLE_DOCUMENTS.items():
            agent = agents[role_code]
            kb = kbs[agent.kb_id]
            ingested = _response_json(
                client.post(
                    "/api/v1/ingest",
                    data={"kb_id": kb.id},
                    files={"file": (filename, content.encode("utf-8"), "text/markdown")},
                )
            )
            check(
                f"ingest_{role_code}",
                int(ingested.get("ingested") or 0) > 0,
                json.dumps(ingested, ensure_ascii=False)[:1500],
            )
            answer = _response_json(
                client.post(
                    "/api/v1/agent/chat",
                    json={"agent_id": agent.id, "query": ROLE_QUERIES[role_code]},
                )
            )
            evidence = answer.get("evidence") or []
            sources = sorted(
                {
                    str(item.get("source") or "")
                    for item in evidence
                    if isinstance(item, dict) and item.get("source")
                }
            )
            check(f"answer_{role_code}", bool((answer.get("answer") or "").strip()), answer.get("answer") or "")
            check(f"evidence_{role_code}", bool(sources), json.dumps(evidence, ensure_ascii=False)[:1500])
            check(
                f"kb_isolation_{role_code}",
                all(Path(source).name == filename for source in sources),
                ", ".join(sources),
            )
            check(
                f"answer_mode_{role_code}",
                answer.get("answer_mode") == "extractive",
                str(answer.get("answer_mode")),
            )
            role_results.append(
                {
                    "role_code": role_code,
                    "agent_id": agent.id,
                    "kb_id": kb.id,
                    "run_id": answer.get("run_id"),
                    "evidence_sources": sources,
                    "answer_preview": (answer.get("answer") or "")[:1200],
                }
            )

        team_chat = _response_json(
            client.post(
                "/api/v1/agent/team/chat",
                json={
                    "query": "开发算法并预计支出，给出灰度建议和人工审批边界",
                    "session_id": "e2e-team-route",
                },
            )
        )
        routed_roles = set((team_chat.get("routing") or {}).get("required_agents") or [])
        claimed_roles = {item.get("role_code") for item in team_chat.get("claims") or []}
        check(
            "team_hybrid_required_roles",
            {"algorithm-engineer", "finance-risk"}.issubset(routed_roles),
            json.dumps(team_chat.get("routing") or {}, ensure_ascii=False)[:2000],
        )
        check("team_chat_claims", len(claimed_roles) == 3, ", ".join(sorted(str(item) for item in claimed_roles)))
        check(
            "team_manager_review",
            (team_chat.get("manager") or {}).get("completion_status")
            in {"ready_for_human_review", "needs_more_work", "blocked"},
            json.dumps(team_chat.get("manager") or {}, ensure_ascii=False)[:2000],
        )
        manager_payload = team_chat.get("manager") or {}
        check(
            "team_manager_no_false_completion",
            not (
                manager_payload.get("completion_status") == "blocked"
                and not manager_payload.get("unresolved_conflicts")
                and all(item.get("status") == "succeeded" for item in team_chat.get("claims") or [])
            ),
            json.dumps(manager_payload, ensure_ascii=False)[:2000],
        )
        ambiguous = _response_json(
            client.post(
                "/api/v1/agent/team/chat",
                json={"query": "这个怎么优化"},
            )
        )
        check(
            "team_low_confidence_clarification",
            ambiguous.get("mode") == "clarification" and not ambiguous.get("run_ids"),
            json.dumps(ambiguous, ensure_ascii=False)[:2000],
        )
        team_chat_result = {
            "confidence": (team_chat.get("routing") or {}).get("confidence"),
            "required_agents": (team_chat.get("routing") or {}).get("required_agents"),
            "optional_agents": (team_chat.get("routing") or {}).get("optional_agents"),
            "manager_status": (team_chat.get("manager") or {}).get("completion_status"),
            "conflict_count": len((team_chat.get("manager") or {}).get("unresolved_conflicts") or []),
            "clarification_mode": ambiguous.get("mode"),
        }

        collaboration_body = {
            "source_event_id": "e2e-digital-team-model-v2-gray",
            "title": "推荐模型 V2 5% 灰度评审",
            "decision_type": "business_event",
            "question": (
                "请评估推荐模型 V2 下周进入 5% 灰度上线：说明依据、风险、"
                "能否进入灰度，以及需要人工审批的事项。"
            ),
            "event_summary": "推荐模型 V2 计划下周进入 5% 灰度。",
            "collaboration_agent_ids": [
                agents["product-manager"].id,
                agents["algorithm-engineer"].id,
                agents["finance-risk"].id,
            ],
            "action_mode": "assisted",
            "requires_approval": True,
            "source_channel": "event_api",
            "amount": 80000,
            "cost_budget_amount": 80000,
        }
        created = _response_json(
            client.post("/api/v1/decision-cases/intake", json=collaboration_body),
            expected=201,
        )
        case_id = str(created["id"])
        detail = _response_json(client.get(f"/api/v1/decision-cases/{case_id}"))
        delegations = detail.get("delegations") or []
        succeeded = [item for item in delegations if item.get("status") == "succeeded"]
        check("collaboration_delegations", len(delegations) == 3, str(len(delegations)))
        check("collaboration_success", len(succeeded) == 3, json.dumps(delegations, ensure_ascii=False)[:2000])
        check(
            "finance_role_task",
            any(
                item.get("to_agent_id") == agents["finance-risk"].id
                and "财务风险职责认领" in str(item.get("task") or "")
                for item in delegations
            ),
            json.dumps(delegations, ensure_ascii=False)[:2000],
        )
        evidence_agent_ids = {
            str(item.get("agent_id"))
            for item in (detail.get("evidence") or [])
            if isinstance(item, dict) and item.get("agent_id")
        }
        expected_agent_ids = {agents[role].id for role in ROLE_DOCUMENTS}
        check(
            "collaboration_evidence_attribution",
            expected_agent_ids.issubset(evidence_agent_ids),
            ", ".join(sorted(evidence_agent_ids)),
        )
        check(
            "human_owner",
            bool(detail.get("final_owner")),
            str(detail.get("final_owner") or ""),
        )
        runs = _response_json(
            client.get("/api/v1/agent-runs", params={"case_id": case_id, "limit": 20})
        )
        run_items = runs.get("items") or []
        check("case_run_count", len(run_items) == 3, str(len(run_items)))
        check(
            "case_run_success",
            all(item.get("status") == "succeeded" for item in run_items),
            json.dumps(run_items, ensure_ascii=False)[:2000],
        )
        running = _response_json(
            client.get("/api/v1/agent-runs", params={"status": "running", "limit": 100})
        )
        check("no_running_runs", int(running.get("total") or 0) == 0, str(running.get("total")))

    db = SessionLocal()
    try:
        running_count = db.query(AgentRun).filter(AgentRun.status == "running").count()
        check("db_no_running_runs", running_count == 0, str(running_count))
    finally:
        db.close()

    return {
        "status": "passed",
        "started_at": started_at,
        "finished_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
        "runtime_dir": str(runtime_dir),
        "team": team,
        "roles": role_results,
        "collaboration": {
            "case_id": case_id,
            "risk_level": detail.get("risk_level"),
            "succeeded_delegations": len(succeeded),
            "evidence_agent_count": len(evidence_agent_ids),
            "final_owner": detail.get("final_owner"),
            "recommendation_preview": (detail.get("recommendation") or "")[:2400],
        },
        "team_chat": team_chat_result,
        "checks": checks,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="运行数字员工团队隔离 E2E")
    parser.add_argument(
        "--output-dir",
        default="",
        help="测试报告目录；省略时在 test-results 下创建时间戳目录",
    )
    args = parser.parse_args()
    stamp = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d-%H%M%S")
    output_dir = (
        Path(args.output_dir).expanduser().resolve()
        if args.output_dir
        else (ROOT / "test-results" / f"digital-employee-team-e2e-{stamp}").resolve()
    )
    if output_dir.exists():
        raise SystemExit(f"输出目录已存在，拒绝覆盖: {output_dir}")
    output_dir.mkdir(parents=True)

    try:
        result = _run(output_dir)
    except Exception as exc:  # noqa: BLE001
        error = traceback.format_exc()
        result = {
            "status": "failed",
            "finished_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
            "output_dir": str(output_dir),
            "error_type": type(exc).__name__,
            "error": str(exc),
        }
        _write_report(output_dir, result, error=error)
        print(json.dumps(_json_summary(result), ensure_ascii=False, indent=2))
        return 1

    _write_report(output_dir, result)
    print(
        json.dumps(
            {
                "status": result["status"],
                "report": str(output_dir / "REPORT.md"),
                "results": str(output_dir / "results.json"),
                "checks": len(result.get("checks") or []),
                "roles": len(result.get("roles") or []),
                "case_id": result.get("collaboration", {}).get("case_id"),
                "risk_level": result.get("collaboration", {}).get("risk_level"),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
