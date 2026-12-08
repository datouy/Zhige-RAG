"""Installed plugin inventory and administrator approval state."""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List

from sqlalchemy.orm import Session

from src.db.database import SessionLocal
from src.db.models import PluginApproval
from src.extensions import list_connector_types, list_llm_providers


VECTOR_PLUGINS = (
    {
        "name": "chroma",
        "type": "vector_store",
        "version": "built-in",
        "permissions": ["vector:read", "vector:write"],
        "description": "本地持久化向量库，适合单节点工作台。",
    },
    {
        "name": "pgvector",
        "type": "vector_store",
        "version": "built-in",
        "permissions": ["vector:read", "vector:write"],
        "description": "PostgreSQL pgvector，支持共享存储与横向扩容。",
    },
    {
        "name": "qdrant",
        "type": "vector_store",
        "version": "built-in",
        "permissions": ["vector:read", "vector:write"],
        "description": "Qdrant REST/本地适配器，支持远程集群和集合隔离。",
    },
)


def _manifest(plugin: Dict[str, Any]) -> Dict[str, Any]:
    canonical = json.dumps(plugin, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return {**plugin, "manifest_checksum": digest, "plugin_id": digest[:32]}


def installed_plugins(db: Session) -> Dict[str, Any]:
    items: List[Dict[str, Any]] = [
        _manifest({**item, "source": "built-in", "origin": "src/vector_store"})
        for item in VECTOR_PLUGINS
    ]
    for connector in list_connector_types():
        items.append(
            _manifest(
                {
                    "name": connector.name,
                    "type": "connector",
                    "version": connector.version or "built-in",
                    "source": connector.source,
                    "origin": connector.origin,
                    "permissions": ["content:read", "knowledge:write"],
                    "description": "增量数据源连接器",
                }
            )
        )
    for provider in list_llm_providers():
        items.append(
            _manifest(
                {
                    "name": provider.name,
                    "type": "llm_provider",
                    "version": provider.version or "external",
                    "source": provider.source,
                    "origin": provider.origin,
                    "permissions": ["prompt:send", "answer:receive"],
                    "description": "LLM provider extension",
                }
            )
        )
    approvals = {
        (row.plugin_id, row.manifest_checksum): row
        for row in db.query(PluginApproval).all()
    }
    for item in items:
        external = item["source"].startswith("entrypoint:")
        approval = approvals.get((item["plugin_id"], item["manifest_checksum"]))
        item["status"] = (
            "enabled"
            if not external
            else (approval.status if approval is not None else "pending")
        )
        item["manageable"] = external
        item["approved_by"] = approval.approved_by if approval else None
        item["updated_at"] = (
            approval.updated_at.isoformat()
            if approval is not None and approval.updated_at
            else None
        )
    items.sort(key=lambda row: (row["type"], row["name"], row["version"]))
    pending = sum(1 for item in items if item["status"] == "pending")
    return {
        "plugins": items,
        "total": len(items),
        "pending": pending,
        "policy": {
            "builtins_enabled": True,
            "external_requires_approval": True,
            "manifest_bound_approval": True,
        },
    }


def decide_plugin(
    db: Session,
    *,
    plugin_id: str,
    checksum: str,
    status: str,
    admin_id: str,
) -> Dict[str, Any]:
    if status not in {"approved", "disabled", "pending"}:
        raise ValueError("插件状态必须为 approved、disabled 或 pending")
    catalog = installed_plugins(db)
    plugin = next(
        (
            item
            for item in catalog["plugins"]
            if item["plugin_id"] == plugin_id
            and item["manifest_checksum"] == checksum
        ),
        None,
    )
    if plugin is None:
        raise LookupError("插件清单不存在或校验和已变化")
    if not plugin["manageable"]:
        raise PermissionError("内置插件由发布配置管理，不能在市场中修改")
    row = (
        db.query(PluginApproval)
        .filter(
            PluginApproval.plugin_id == plugin_id,
            PluginApproval.manifest_checksum == checksum,
        )
        .first()
    )
    if row is None:
        row = PluginApproval(
            plugin_id=plugin_id,
            plugin_type=plugin["type"],
            name=plugin["name"],
            version=plugin["version"],
            manifest_checksum=checksum,
        )
        db.add(row)
    row.status = status
    row.approved_by = admin_id if status == "approved" else None
    db.commit()
    db.refresh(row)
    return {
        "plugin_id": row.plugin_id,
        "name": row.name,
        "type": row.plugin_type,
        "status": row.status,
        "manifest_checksum": row.manifest_checksum,
        "approved_by": row.approved_by,
    }


def assert_extension_allowed(name: str, plugin_type: str) -> None:
    """Fail closed when an entry-point extension is not approved at runtime.

    Built-in and explicitly registered in-process extensions remain trust anchors.
    Only installed entry points participate in the administrator marketplace.
    """
    normalized = str(name or "").strip().lower()
    if plugin_type == "connector":
        info = next((item for item in list_connector_types() if item.name == normalized), None)
        description = "增量数据源连接器"
        permissions = ["content:read", "knowledge:write"]
    elif plugin_type == "llm_provider":
        info = next((item for item in list_llm_providers() if item.name == normalized), None)
        description = "LLM provider extension"
        permissions = ["prompt:send", "answer:receive"]
    else:
        raise ValueError("未知插件类型")
    if info is None or not info.source.startswith("entrypoint:"):
        return
    manifest = _manifest(
        {
            "name": info.name,
            "type": plugin_type,
            "version": info.version or "external",
            "source": info.source,
            "origin": info.origin,
            "permissions": permissions,
            "description": description,
        }
    )
    db = SessionLocal()
    try:
        approval = (
            db.query(PluginApproval)
            .filter(
                PluginApproval.plugin_id == manifest["plugin_id"],
                PluginApproval.manifest_checksum == manifest["manifest_checksum"],
                PluginApproval.status == "approved",
            )
            .first()
        )
    finally:
        db.close()
    if approval is None:
        raise PermissionError(f"插件 {info.name!r} 尚未由管理员批准或清单已变化")


__all__ = ["assert_extension_allowed", "decide_plugin", "installed_plugins"]
