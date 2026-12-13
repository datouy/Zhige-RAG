"""Runtime topology and product capabilities exposed to operators and clients."""
from __future__ import annotations

import os
from typing import Any, Dict
from urllib.parse import urlparse

from src.version import APP_NAME, APP_VERSION


def _backend(value: Any, default: str) -> str:
    return str(value or default).strip().lower()


def _local_endpoint(value: Any) -> bool:
    host = (urlparse(str(value or "")).hostname or "").lower()
    if not host:
        return True
    return host in {"localhost", "127.0.0.1", "::1", "host.docker.internal"} or host.startswith(
        ("10.", "192.168.")
    )


def answer_capabilities(cfg: Dict[str, Any]) -> Dict[str, Any]:
    llm_cfg = cfg.get("llm") or {}
    backend = _backend(llm_cfg.get("backend"), "extractive")
    if backend == "extractive":
        return {
            "mode": "extractive",
            "label": "原文摘录",
            "supports_generation": False,
            "supports_article_summary": False,
            "supports_rewrite": False,
            "supports_open_writing": False,
            "data_boundary": "local",
            "cost_model": "local_compute",
            "latency_profile": "retrieval_only",
            "notice": "直接返回知识库原文摘录；文章级总结、改写和开放式写作需要使用生成式模型。",
        }

    backend_cfg = llm_cfg.get(backend) if isinstance(llm_cfg.get(backend), dict) else {}
    if backend == "openai":
        data_boundary = "external_service"
        cost_model = "provider_token_billing"
    elif backend == "ollama" and not _local_endpoint(backend_cfg.get("base_url")):
        data_boundary = "private_network_service"
        cost_model = "external_compute"
    else:
        data_boundary = "local"
        cost_model = "local_compute"
    return {
        "mode": "generative",
        "label": "生成式回答",
        "backend": backend,
        "supports_generation": True,
        "supports_article_summary": True,
        "supports_rewrite": True,
        "supports_open_writing": True,
        "data_boundary": data_boundary,
        "cost_model": cost_model,
        "latency_profile": "retrieval_plus_generation",
        "notice": (
            "生成式模式会增加模型延迟和成本；使用远程服务时，检索上下文和问题会离开本机。"
            if data_boundary != "local"
            else "生成式模式会使用本地算力，并增加模型加载与生成延迟。"
        ),
    }


def deployment_profile(cfg: Dict[str, Any]) -> Dict[str, Any]:
    vector_cfg = cfg.get("vector_store") or {}
    kg_cfg = cfg.get("knowledge_graph") or {}
    vector_backend = _backend(
        os.getenv("VECTOR_STORE_BACKEND") or vector_cfg.get("backend"),
        "chroma",
    )
    graph_backend = _backend(
        os.getenv("KG_BACKEND") or kg_cfg.get("backend"),
        "sqlite",
    )
    task_backend = _backend(os.getenv("INGEST_JOB_BACKEND"), "json")
    local_vector = vector_backend in {"chroma", "local"}
    local_graph = graph_backend in {"sqlite", "local"}
    local_tasks = task_backend in {"json", "local", "file"}
    locally_bound = local_vector or local_graph or local_tasks
    declared_mode = _backend(os.getenv("ZHIGE_DEPLOYMENT_MODE"), "single-node")
    reasons = []
    if local_vector:
        reasons.append("本地 Chroma 单写向量库")
    if local_graph:
        reasons.append("本地 SQLite 知识图谱")
    if local_tasks:
        reasons.append("本地文件入库任务状态")
    ha_capable = not locally_bound
    return {
        "declared_mode": declared_mode,
        "topology": "multi-node" if ha_capable else "single-node",
        "ha_supported": ha_capable,
        "horizontal_scaling_supported": ha_capable,
        "rolling_upgrade_supported": ha_capable,
        "upgrade_downtime": "brief" if locally_bound else "none",
        "vector_backend": vector_backend,
        "graph_backend": graph_backend,
        "task_state_backend": task_backend,
        "local_single_writer_storage": locally_bound,
        "centralized_vector_store": not local_vector,
        "centralized_graph_store": not local_graph,
        "centralized_task_state": not local_tasks,
        "reasons": reasons,
        "restore_mode": "restart_required",
    }


def external_source_capabilities(cfg: Dict[str, Any]) -> Dict[str, Any]:
    web_cfg = cfg.get("web_search") or {}
    loader_cfg = cfg.get("document_loader") or {}
    return {
        "public_web_search": {
            "enabled": bool(web_cfg.get("enabled")),
            "mode": "self_hosted_openserp",
            "freshness": "on_demand",
            "dependencies": ["上游搜索引擎可用性与限流策略"],
        },
        "web_page_ingest": {
            "mode": "http_fetch_with_render_fallback",
            "limitations": ["登录页", "付费墙", "验证码", "反爬与客户端渲染"],
        },
        "scanned_documents": {
            "mode": "ocr_fallback",
            "ocr_enabled": bool((loader_cfg.get("ocr") or {}).get("enabled", True)),
            "limitations": ["扫描质量", "复杂表格", "手写体与低分辨率图片"],
        },
        "connectors": {
            "mode": "polling_with_optional_webhook",
            "realtime": "webhook_triggered",
            "fallback": "scheduled_polling",
            "webhook_signature": "shared_secret_or_github_hmac",
        },
    }


def enterprise_capabilities(cfg: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "document_acl_templates": True,
        "directory_sync": {
            "mode": "scim_v2_users_and_groups",
            "groups_sync": True,
            "group_knowledge_mapping": True,
            "sso": bool(os.getenv("ZHIGE_OIDC_AUTHORIZATION_ENDPOINT", "").strip()),
            "sso_protocol": "oidc_authorization_code",
        },
        "mcp": {
            "approval_workflow": True,
            "container_sandbox": _backend(os.getenv("MCP_SANDBOX_MODE"), "auto")
            in {"container", "auto"},
            "default_mode": "container_if_available_else_host_process",
            "team_mode_host_process_requires_override": True,
            "cross_machine_runner": bool(os.getenv("MCP_SANDBOX_DOCKER_HOST", "").strip()),
        },
        "decision_loop": {
            "case_management": True,
            "risk_levels": ["low", "medium", "high", "critical"],
            "action_modes": ["auto", "assisted", "manual", "blocked"],
            "human_review": True,
            "outcome_capture": True,
            "multi_level_approval": True,
            "event_ledger": True,
            "memory_ledger": True,
            "rag_auto_intake": True,
            "http_execution_adapters": True,
            "idempotency_and_compensation": True,
            "sla_escalation": True,
            "organization_learning": True,
        },
        "workspace_restore": {
            "atomic_stage": True,
            "in_place_reload": False,
            "restart_required": True,
            "auto_restart_allowed": os.getenv(
                "ZHIGE_RESTORE_AUTO_RESTART_ALLOWED", "1"
            ).lower()
            not in {"0", "false", "no", "off"},
        },
    }


def capabilities(cfg: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "application": APP_NAME,
        "version": APP_VERSION,
        "answer": answer_capabilities(cfg),
        "deployment": deployment_profile(cfg),
        "external_sources": external_source_capabilities(cfg),
        "enterprise": enterprise_capabilities(cfg),
    }


def validate_runtime_profile(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Fail fast when an operator explicitly requests an unsupported HA topology."""
    profile = deployment_profile(cfg)
    declared = profile["declared_mode"]
    if declared in {"ha", "multi-node", "multi-node-ha"} and not profile["ha_supported"]:
        raise RuntimeError(
            "ZHIGE_DEPLOYMENT_MODE 请求高可用，但向量库、图谱或任务状态仍使用本地单写存储"
        )
    return profile


__all__ = [
    "answer_capabilities",
    "capabilities",
    "deployment_profile",
    "enterprise_capabilities",
    "external_source_capabilities",
    "validate_runtime_profile",
]
