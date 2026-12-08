"""Runtime topology and product capabilities exposed to operators and clients."""
from __future__ import annotations

import os
from typing import Any, Dict
from urllib.parse import urlparse

from src.version import APP_NAME, APP_VERSION


def _backend(value: Any, default: str) -> str:
    return str(value or default).strip().lower()


def _is_shared_postgres_url(value: Any) -> bool:
    url = str(value or "").strip().lower()
    return url.startswith(("postgresql://", "postgresql+", "postgres://", "postgres+"))


def _is_shared_redis_url(value: Any) -> bool:
    url = str(value or "").strip().lower()
    return (
        url.startswith(("redis://", "rediss://", "redis+sentinel://"))
        and not url.startswith("memory://")
    )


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
    database_url = os.getenv("DATABASE_URL", "").strip()
    raw_storage_mode = _backend(os.getenv("RAW_STORAGE_MODE"), "local")
    object_storage_mode = raw_storage_mode in {
        "s3",
        "minio",
        "object",
        "object-storage",
        "object_storage",
    }
    object_storage_bucket = os.getenv("RAW_STORAGE_S3_BUCKET", "").strip()
    redis_url = os.getenv("REDIS_URL", "").strip()
    rate_limit_url = os.getenv("RATE_LIMIT_STORAGE_URL", "").strip() or redis_url
    cache_url = os.getenv("CACHE_STORAGE_URL", "").strip() or redis_url

    # A backend name alone is not a deployment guarantee: SQLite and JSON are
    # still local, even when selected through the generic ``database`` mode.
    # Require the storage technologies used by the implementation today. A
    # future backend must be added deliberately rather than inheriting HA by
    # falling outside a local-backend denylist.
    qdrant_url = (
        os.getenv("QDRANT_URL", "").strip()
        or str(vector_cfg.get("qdrant_url") or "").strip()
    )
    shared_vector = vector_backend == "pgvector" or (
        vector_backend == "qdrant" and qdrant_url.startswith(("http://", "https://"))
    )
    shared_graph = graph_backend == "neo4j"
    shared_tasks = (
        task_backend in {"database", "db", "postgres", "postgresql"}
        and _is_shared_postgres_url(database_url)
    )
    shared_file_volume = raw_storage_mode in {"shared-filesystem", "shared_fs", "rwx"}
    shared_object_storage = object_storage_mode and bool(object_storage_bucket)
    shared_raw_files = shared_file_volume or shared_object_storage
    shared_rate_limit = _is_shared_redis_url(rate_limit_url)
    shared_cache = _is_shared_redis_url(cache_url)
    shared_redis = shared_rate_limit and shared_cache
    all_shared = all(
        (
            shared_vector,
            shared_graph,
            shared_tasks,
            shared_raw_files,
            shared_redis,
        )
    )
    declared_mode = _backend(os.getenv("ZHIGE_DEPLOYMENT_MODE"), "single-node")
    reasons: list[str] = []
    unmet: list[str] = []
    if not shared_vector:
        reasons.append(f"向量库 {vector_backend or 'unknown'} 不是共享 pgvector/Qdrant")
        unmet.append("vector_store=pgvector|qdrant")
    if not shared_graph:
        reasons.append(f"图谱 {graph_backend or 'unknown'} 不是共享 Neo4j")
        unmet.append("knowledge_graph=neo4j")
    if not shared_tasks:
        reasons.append("入库任务状态不是共享 PostgreSQL")
        unmet.append("ingest_jobs=database+PostgreSQL")
    if not shared_raw_files:
        if object_storage_mode:
            reasons.append("对象存储模式未配置 RAW_STORAGE_S3_BUCKET")
        else:
            reasons.append("上传原文未使用共享文件卷或对象存储")
        unmet.append("RAW_STORAGE_MODE=shared-filesystem|s3")
    if not shared_redis:
        reasons.append("限流与缓存未同时配置共享 Redis")
        unmet.append("REDIS_URL/RATE_LIMIT_STORAGE_URL/CACHE_STORAGE_URL")
    return {
        "declared_mode": declared_mode,
        "topology": "shared-storage" if all_shared else "single-node",
        "ha_supported": all_shared,
        "horizontal_scaling_supported": all_shared,
        "rolling_upgrade_supported": all_shared,
        "upgrade_downtime": "none" if all_shared else "brief",
        "vector_backend": vector_backend,
        "vector_remote_endpoint": bool(
            vector_backend == "qdrant" and qdrant_url.startswith(("http://", "https://"))
        ),
        "graph_backend": graph_backend,
        "task_state_backend": task_backend,
        "task_database_shared": shared_tasks,
        "raw_storage_mode": raw_storage_mode,
        "raw_storage_shared": shared_raw_files,
        "raw_storage_shared_filesystem": shared_file_volume,
        "raw_storage_object_storage": shared_object_storage,
        "rate_limit_shared": shared_rate_limit,
        "cache_shared": shared_cache,
        "redis_shared": shared_redis,
        "object_storage_supported": True,
        "local_single_writer_storage": not all_shared,
        "unmet_ha_requirements": unmet,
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
            "mode": "scim_v2_groups",
            "groups_sync": True,
            "sso": True,
            "sso_protocols": ["OIDC", "SAML 2.0"],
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
    declared = profile["declared_mode"]
    if declared in {"ha", "multi-node", "multi-node-ha"} and not profile["ha_supported"]:
        missing = "、".join(profile["unmet_ha_requirements"]) or "共享存储前置条件"
        raise RuntimeError(
            f"ZHIGE_DEPLOYMENT_MODE 请求高可用，但以下前置条件未满足：{missing}"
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
