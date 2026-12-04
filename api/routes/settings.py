"""模型设置路由——让用户在界面上切换模型来源。

端点：

- GET    /api/v1/settings/model         读取当前 LLM / Embedding 配置（Key 脱敏）
- PUT    /api/v1/settings/model         更新配置并**立即生效**（写 local_overrides.yaml）
- POST   /api/v1/settings/model/test    测试某个后端是否可用（不写入配置）
- DELETE /api/v1/settings/model         清除界面覆盖，恢复到 config.yaml
- POST   /api/v1/settings/dictionary/reload  热加载自定义词典并失效 BM25

设计说明见 :mod:`src.settings_service`：界面改动写在
``config/local_overrides.yaml``，不碰 ``config/config.yaml``，
因此手写的注释与注释里的说明不会丢。
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from src.db.models import User
from src.middleware.identity import get_current_user
from src.team_auth import require_admin_user
from src.settings_service import (
    SettingsError,
    clear_overrides,
    get_model_settings,
    test_model_connection,
    update_model_settings,
)
from src.utils import get_logger

logger = get_logger("api.routes.settings")

router = APIRouter()


class BackendSection(BaseModel):
    """某个后端的连接参数。"""
    model: Optional[str] = Field(None, description="模型名，如 qwen3:4b-instruct-2507-q4_K_M / deepseek-chat")
    base_url: Optional[str] = Field(None, description="服务地址，如 http://localhost:11434/v1")
    api_key: Optional[str] = Field(None, description="API Key（本地服务可留空）")


class KindSettings(BaseModel):
    """一类组件（llm 或 embedding）的设置。"""
    model_config = ConfigDict(extra="allow")
    backend: Optional[str] = Field(None, description="local | ollama | openai")
    ollama: Optional[BackendSection] = None
    openai: Optional[BackendSection] = None


class VisionSettings(BaseModel):
    enabled: Optional[bool] = None
    base_url: Optional[str] = None
    model: Optional[str] = None
    api_key: Optional[str] = None
    timeout: Optional[float] = Field(None, ge=1, le=600)
    max_images_per_document: Optional[int] = Field(None, ge=1, le=500)


class ModelSettingsBody(BaseModel):
    llm: Optional[KindSettings] = None
    embedding: Optional[KindSettings] = None
    vision: Optional[VisionSettings] = None


class TestBody(BaseModel):
    kind: str = Field("llm", pattern="^(llm|embedding)$")
    backend: str = Field(..., description="local | ollama | openai")
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    model: Optional[str] = None


@router.get("/api/v1/settings/model", tags=["设置"])
async def api_get_model_settings(
    current_user: User = Depends(get_current_user),
) -> Dict[str, Any]:
    """读取当前模型配置（api_key 已脱敏）。"""
    try:
        return get_model_settings()
    except Exception as exc:  # noqa: BLE001
        logger.error("读取模型设置失败: %s", exc)
        raise HTTPException(status_code=500, detail="读取模型设置失败") from exc


@router.get("/api/v1/settings/providers", tags=["设置"])
async def api_list_llm_providers(
    current_user: User = Depends(get_current_user),
) -> Dict[str, Any]:
    """List built-in and package-provided LLM provider factories."""
    del current_user
    from src.extensions import list_llm_providers
    from src.llm_provider import SUPPORTED_BACKENDS

    items = {name: "builtin" for name in SUPPORTED_BACKENDS}
    items.update({item.name: item.source for item in list_llm_providers()})
    return {
        "providers": [
            {"name": name, "source": items[name]} for name in sorted(items)
        ],
        "total": len(items),
    }


@router.put("/api/v1/settings/model", tags=["设置"])
async def api_update_model_settings(
    body: ModelSettingsBody,
    current_user: User = Depends(require_admin_user),
) -> Dict[str, Any]:
    """更新模型配置并**立即生效**（无需重启）。

    返回体里的 ``warnings`` 要展示给用户 —— 尤其是切换 Embedding 后端时，
    向量库会切到独立 collection，旧文档需要重新入库。
    """
    try:
        payload = body.model_dump(exclude_none=True)
        return update_model_settings(payload)
    except SettingsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        logger.error("更新模型设置失败: %s", exc)
        raise HTTPException(status_code=500, detail=f"更新模型设置失败：{exc}") from exc


@router.post("/api/v1/settings/model/test", tags=["设置"])
def api_test_model(
    body: TestBody,
    current_user: User = Depends(require_admin_user),
) -> Dict[str, Any]:
    """测试连接。不写入任何配置，可以放心试。"""
    try:
        return test_model_connection(body.model_dump(exclude_none=True))
    except Exception as exc:  # noqa: BLE001
        logger.error("测试连接失败: %s", exc)
        raise HTTPException(status_code=500, detail=f"测试失败：{exc}") from exc


@router.post("/api/v1/settings/models", tags=["设置"])
async def api_fetch_remote_models(
    body: TestBody,
    current_user: User = Depends(require_admin_user),
) -> Dict[str, Any]:
    """从远程服务拉取模型列表（不写配置，供界面下拉选择）。"""
    try:
        from src.settings_service import fetch_remote_models
        return fetch_remote_models(body.model_dump(exclude_none=True))
    except Exception as exc:  # noqa: BLE001
        logger.error("拉取模型列表失败: %s", exc)
        raise HTTPException(status_code=500, detail=f"拉取模型列表失败：{exc}") from exc


@router.delete("/api/v1/settings/model", tags=["设置"])
async def api_clear_model_settings(
    current_user: User = Depends(require_admin_user),
) -> Dict[str, Any]:
    """清除界面覆盖，恢复到 ``config/config.yaml`` 的配置。"""
    from api.deps import _reset_cached_config, reset_all_singletons

    clear_overrides()
    _reset_cached_config()
    reset_all_singletons()
    result = get_model_settings()
    result["warnings"] = ["已恢复为 config/config.yaml 中的配置"]
    return result


@router.post("/api/v1/settings/dictionary/reload", tags=["设置"])
async def api_reload_dictionary(
    current_user: User = Depends(get_current_user),
) -> Dict[str, Any]:
    """热加载固定路径的自定义词典，并让 BM25 在下次查询时重建。"""
    if not current_user.is_admin:
        raise HTTPException(status_code=403, detail="仅管理员可热加载全局词典")

    from api.deps import get_runtime_config
    from src.vector_store import reload_custom_dictionary

    try:
        cfg = get_runtime_config()
        path = (
            (cfg.get("text_splitter") or {}).get("custom_dict_path")
            or "config/custom_dict.txt"
        )
        result = reload_custom_dictionary(str(path))
        result["status"] = "ok"
        result["bm25_rebuild"] = "next_query"
        return result
    except Exception as exc:  # noqa: BLE001
        logger.error("热加载自定义词典失败: %s", exc)
        raise HTTPException(status_code=500, detail=f"热加载自定义词典失败：{exc}") from exc
