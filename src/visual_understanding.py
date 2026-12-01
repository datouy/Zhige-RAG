"""Optional visual descriptions for scanned pages and embedded images.

OCR extracts text but loses chart trends, diagrams and screenshots. This module
calls an OpenAI-compatible vision model when explicitly configured. Every
failure is non-fatal: ingestion keeps OCR/text and logs why no caption exists.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Dict, Optional

from src.http_client import build_headers, opener_for
from src.utils import get_logger, resolve_path

logger = get_logger("visual_understanding")

_MEMORY_CACHE: Dict[str, str] = {}
_MAX_MEMORY_CACHE = 64


def _config(cfg: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    cfg = dict(cfg or {})
    if not cfg.get("base_url"):
        cfg["base_url"] = os.getenv("VISION_BASE_URL", "")
    if not cfg.get("model"):
        cfg["model"] = os.getenv("VISION_MODEL", "")
    if not cfg.get("api_key"):
        cfg["api_key"] = os.getenv("VISION_API_KEY", "")
    return cfg


def vision_available(cfg: Optional[Dict[str, Any]]) -> bool:
    resolved = _config(cfg)
    return bool(
        resolved.get("enabled")
        and str(resolved.get("base_url") or "").strip()
        and str(resolved.get("model") or "").strip()
    )


def _cache_path() -> Path:
    return resolve_path("data/cache/vision_captions.json")


def _load_disk_cache() -> Dict[str, str]:
    try:
        data = json.loads(_cache_path().read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_disk_cache(cache: Dict[str, str]) -> None:
    try:
        path = _cache_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(dict(list(cache.items())[-500:]), ensure_ascii=False),
            encoding="utf-8",
        )
        tmp.replace(path)
    except Exception as exc:  # noqa: BLE001
        logger.debug("视觉描述缓存写入失败: %s", exc)


def _cache_key(data: bytes, cfg: Dict[str, Any]) -> str:
    raw = (
        hashlib.sha256(data).hexdigest()
        + "|"
        + str(cfg.get("base_url") or "")
        + "|"
        + str(cfg.get("model") or "")
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def describe_image(
    data: bytes,
    cfg: Optional[Dict[str, Any]],
    *,
    mime_type: str = "image/png",
    context: str = "",
) -> str:
    """Return a concise Chinese description, or an empty string when disabled."""
    resolved = _config(cfg)
    if not vision_available(resolved) or not data:
        return ""
    key = _cache_key(data, resolved)
    if key in _MEMORY_CACHE:
        return _MEMORY_CACHE[key]
    disk = _load_disk_cache()
    if key in disk:
        _MEMORY_CACHE[key] = disk[key]
        return disk[key]

    base_url = str(resolved.get("base_url")).rstrip("/")
    url = f"{base_url}/chat/completions"
    data_uri = f"data:{mime_type};base64,{base64.b64encode(data).decode('ascii')}"
    prompt = str(
        resolved.get("prompt")
        or "请用中文描述这张图片对知识检索有价值的信息：标题、图表趋势、关键数字、流程关系、"
        "产品外观或界面字段。忽略纯装饰元素。只输出客观描述，不猜测看不清的内容，不超过 300 字。"
    )
    if context.strip():
        prompt += f"\n文档上下文：{context.strip()[:300]}"
    payload = {
        "model": str(resolved.get("model")),
        "temperature": 0.1,
        "max_tokens": int(resolved.get("max_tokens", 500) or 500),
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": data_uri}},
                ],
            }
        ],
    }
    request_headers = build_headers(str(resolved.get("api_key") or ""))
    request_headers["Content-Type"] = "application/json"
    try:
        import urllib.request

        req = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=request_headers,
            method="POST",
        )
        with opener_for(url).open(
            req, timeout=float(resolved.get("timeout", 90.0) or 90.0)
        ) as response:
            decoded = json.loads(response.read().decode("utf-8", errors="ignore"))
        choices = decoded.get("choices") or []
        message = (choices[0].get("message") or {}) if choices else {}
        caption = str(message.get("content") or "").strip()
    except Exception as exc:  # noqa: BLE001 - optional enhancement
        logger.warning("图片视觉描述生成失败（保留 OCR/正文）: %s", exc)
        return ""
    if not caption:
        return ""
    _MEMORY_CACHE[key] = caption[:2000]
    while len(_MEMORY_CACHE) > _MAX_MEMORY_CACHE:
        _MEMORY_CACHE.pop(next(iter(_MEMORY_CACHE)))
    disk[key] = caption[:2000]
    _save_disk_cache(disk)
    return caption[:2000]


__all__ = ["describe_image", "vision_available"]
