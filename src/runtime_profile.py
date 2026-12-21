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
    raw_cfg = cfg.get("raw_storage") or {}

    vector_raw = _backend(
        os.getenv("VECTOR_STORE_BACKEND") or vector_cfg.get("backend"),
        "chroma",
    )
    if vector_raw in {"pgvector", "pg", "postgres", "postgresql", "database"}:
        vector_backend = "pgvector"
    else:
        vector_backend = "chroma"

    graph_raw = _backend(os.getenv("KG_BACKEND") or kg_cfg.get("backend"), "sqlite")
    graph_backend = "postgres" if graph_raw in {"postgres", "postgresql", "database", "sql"} else graph_raw
    graph_env = os.getenv("KG_ENABLED")
    if graph_env is not None and graph_env.strip() != "":
        graph_enabled = graph_env.strip().lower() in {"1", "true", "yes", "on"}
    else:
        graph_enabled = bool(kg_cfg.get("enabled", False))

    raw_raw = _backend(os.getenv("RAW_STORAGE_BACKEND") or raw_cfg.get("backend"), "local")
    raw_backend = "postgres" if raw_raw in {"postgres", "postgresql", "database", "db", "sql"} else "local"

    task_backend_raw = _backend(os.getenv("INGEST_JOB_BACKEND"), "json")
    if task_backend_raw in {"sql", "database", "postgres", "postgresql"}:
        task_backend = "sql"
    elif task_backend_raw in {"json", "local", "file"}:
        task_backend = "json"
    else:
        task_backend = task_backend_raw
    local_vector = vector_backend != "pgvector"
    # ``knowledge_graph.enabled`` controls automatic extraction, while the
    # KG API can still lazily create its backend on demand.  Treat a local
    # SQLite backend as single-writer even when auto-build is disabled.
    local_graph = graph_backend not in {"postgres", "neo4j"}
    local_tasks = task_backend in {"json", "local", "file"}
    local_raw = raw_backend != "postgres"

    # 多副本下答案缓存、限流与租户配额各自读取不同的环境变量。三者都
    # 必须指向共享 Redis；只配置其中一个不足以让所有 Pod 看到相同计数。
    def _shared_redis_url(raw_url: str) -> bool:
        value = str(raw_url or "").strip()
        if not value or value.startswith("memory://"):
            return False
        parsed = urlparse(value)
        host = (parsed.hostname or "").lower()
        return parsed.scheme in {"redis", "rediss"} and bool(host) and host not in {
            "localhost",
            "127.0.0.1",
            "::1",
            "host.docker.internal",
        }

    redis_url = os.getenv("REDIS_URL", "").strip()
    cache_url = os.getenv("CACHE_STORAGE_URL", "").strip() or redis_url
    rate_url = os.getenv("RATE_LIMIT_STORAGE_URL", "").strip() or redis_url
    quota_url = redis_url or os.getenv("RATE_LIMIT_STORAGE_URL", "").strip()
    shared_cache = _shared_redis_url(cache_url)
    shared_rate_limit = _shared_redis_url(rate_url)
    shared_quota = _shared_redis_url(quota_url)
    shared_redis = shared_cache and shared_rate_limit and shared_quota

    locally_bound = local_vector or local_graph or local_tasks or local_raw
    declared_mode = _backend(os.getenv("ZHIGE_DEPLOYMENT_MODE"), "single-node")
    reasons: list[str] = []
    if local_vector:
        reasons.append("本地 Chroma 单写向量库")
    if local_graph:
        reasons.append("本地 SQLite 知识图谱")
    if local_tasks:
        reasons.append("本地文件入库任务状态")
    if local_raw:
        reasons.append("本地原始文件目录单写存储")
    if not shared_redis:
        missing = [
            label
            for label, ready in (
                ("答案缓存", shared_cache),
                ("限流", shared_rate_limit),
                ("租户配额", shared_quota),
            )
            if not ready
        ]
        reasons.append("限流/缓存/配额未全部配置共享 Redis（缺少" + "、".join(missing) + "）")
    if vector_backend == "pgvector":
        database_url = os.getenv("DATABASE_URL", "").strip().lower()
        if not database_url.startswith(("postgres://", "postgresql")):
            reasons.append("pgvector 要求主数据库 DATABASE_URL 指向 PostgreSQL")

    ha_supported = not reasons
    transaction_mode = (
        "postgres_acid"
        if vector_backend == "pgvector"
        and raw_backend == "postgres"
        and task_backend == "sql"
        and graph_backend == "postgres"
        else "compensating"
    )
    return {
        "declared_mode": declared_mode,
        "topology": "shared-state-ha" if ha_supported else "single-node",
        "ha_supported": ha_supported,
        "horizontal_scaling_supported": ha_supported,
        "rolling_upgrade_supported": ha_supported,
        "upgrade_downtime": "none" if ha_supported else ("brief" if locally_bound else "unverified"),
        "vector_backend": vector_backend,
        "lexical_backend": "postgres_fts" if vector_backend == "pgvector" else "local_bm25",
        "raw_backend": raw_backend,
        "graph_backend": graph_backend,
        "graph_enabled": graph_enabled,
        "task_state_backend": task_backend,
        "shared_cache_backend": "redis" if shared_redis else "memory",
        "shared_cache": shared_cache,
        "shared_rate_limit": shared_rate_limit,
        "shared_quota": shared_quota,
        "transaction_mode": transaction_mode,
        "local_single_writer_storage": locally_bound,
        "reasons": reasons,
        # Restoring a PostgreSQL dump rewrites shared tables; running API or
        # worker replicas must be stopped first even when normal rollouts are
        # zero-downtime.
        "restore_mode": (
            "maintenance_window_required" if ha_supported else "restart_required"
        ),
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
            "mode": "scim_v2_user_provisioning",
            "groups_sync": False,
            "sso": False,
        },
        "mcp": {
            "approval_workflow": True,
            "container_sandbox": _backend(os.getenv("MCP_SANDBOX_MODE"), "process")
            == "container",
            "cross_machine_runner": bool(os.getenv("MCP_SANDBOX_DOCKER_HOST", "").strip()),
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
    if profile["task_state_backend"] not in {"json", "sql"}:
        raise RuntimeError(
            "不支持的 INGEST_JOB_BACKEND；可选值为 json（本地兼容）或 sql（生产推荐）"
        )
    declared = profile["declared_mode"]
    if declared in {"ha", "multi-node", "multi-node-ha"} and not profile["ha_supported"]:
        detail = "；".join(profile.get("reasons") or [])
        raise RuntimeError(
            "ZHIGE_DEPLOYMENT_MODE 请求高可用，但存在本地单写存储或未共享的运行状态"
            + (f"：{detail}" if detail else "")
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
