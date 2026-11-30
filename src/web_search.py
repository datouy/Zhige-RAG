"""OpenSERP-backed web search and page extraction.

OpenSERP is an optional self-hosted sidecar.  Keeping it behind this module
means the RAG service can continue using its existing URL importer when the
sidecar is unavailable, while search result imports get browser-backed
extraction and clean Markdown when OpenSERP is healthy.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

from src.http_client import opener_for
from src.utils import clean_text, get_logger

logger = get_logger("web_search")

SUPPORTED_ENGINES = {"google", "bing", "baidu", "duckduckgo", "yandex", "ecosia"}
DEFAULT_ENGINES = ("baidu", "bing", "duckduckgo", "google")


class WebSearchError(RuntimeError):
    """A user-safe OpenSERP failure."""

    def __init__(self, message: str, *, status_code: int = 502, code: str = "web_search_failed"):
        super().__init__(message)
        self.status_code = status_code
        self.code = code


def _section(cfg: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    section = (cfg or {}).get("web_search") or {}
    return section if isinstance(section, dict) else {}


def _truthy(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _base_url(section: Dict[str, Any]) -> str:
    value = str(section.get("base_url") or "http://127.0.0.1:7000").strip()
    return value.rstrip("/")


def _timeout(section: Dict[str, Any], default: float = 30.0) -> float:
    try:
        return max(1.0, min(120.0, float(section.get("timeout") or default)))
    except (TypeError, ValueError):
        return default


def _headers(section: Dict[str, Any]) -> Dict[str, str]:
    headers = {"Accept": "application/json", "User-Agent": "Zhige-RAG/OpenSERP"}
    token = str(section.get("api_token") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _request_json(
    url: str,
    *,
    section: Dict[str, Any],
    timeout: float,
    payload: Optional[Dict[str, Any]] = None,
) -> Any:
    data = None
    headers = _headers(section)
    method = "GET"
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
        method = "POST"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with opener_for(url).open(request, timeout=timeout) as response:
            body = response.read(8 * 1024 * 1024 + 1)
            if len(body) > 8 * 1024 * 1024:
                raise WebSearchError("OpenSERP 响应过大，已拒绝处理", code="web_search_response_too_large")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="ignore")[:500]
        except Exception:
            pass
        if exc.code == 429:
            raise WebSearchError(
                "OpenSERP 或上游搜索引擎触发限流，请稍后重试",
                status_code=429,
                code="web_search_rate_limited",
            ) from exc
        if exc.code in {502, 503, 504}:
            raise WebSearchError(
                "OpenSERP 暂时无法取得搜索结果，请稍后重试",
                status_code=503,
                code="web_search_upstream_unavailable",
            ) from exc
        logger.warning("OpenSERP HTTP %s: %s", exc.code, detail)
        raise WebSearchError(
            f"OpenSERP 请求失败（HTTP {exc.code}）",
            code="web_search_http_error",
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.warning("OpenSERP 不可达: %s", exc)
        raise WebSearchError(
            "无法连接 OpenSERP，请先运行 scripts/openserp.ps1 start",
            status_code=503,
            code="web_search_unavailable",
        ) from exc

    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WebSearchError(
            "OpenSERP 返回了无法解析的响应",
            code="web_search_invalid_response",
        ) from exc


def _engine_list(section: Dict[str, Any]) -> List[str]:
    raw = section.get("engines") or DEFAULT_ENGINES
    if isinstance(raw, str):
        raw = [item.strip() for item in raw.split(",")]
    engines: List[str] = []
    for item in raw if isinstance(raw, (list, tuple)) else []:
        name = str(item).strip().lower()
        if name in {"duck", "ddg"}:
            name = "duckduckgo"
        if name in SUPPORTED_ENGINES and name not in engines:
            engines.append(name)
    return engines or list(DEFAULT_ENGINES)


def _normalize_url(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        parsed = urllib.parse.urlsplit(raw)
    except ValueError:
        return ""
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return ""
    path = parsed.path or "/"
    return urllib.parse.urlunsplit(
        (parsed.scheme.lower(), parsed.netloc.lower(), path, parsed.query, "")
    )


def normalize_result_url(value: Any) -> str:
    """Public canonicalizer shared by search and import endpoints."""
    return _normalize_url(value)


def is_enabled(cfg: Optional[Dict[str, Any]]) -> bool:
    section = _section(cfg)
    return _truthy(section.get("enabled"), True)


def search_web(
    cfg: Dict[str, Any],
    *,
    query: str,
    engine: str = "auto",
    limit: int = 10,
) -> Dict[str, Any]:
    """Search OpenSERP and return normalized organic results."""
    section = _section(cfg)
    if not is_enabled(cfg):
        raise WebSearchError(
            "网页搜索未启用，请在 config/config.yaml 打开 web_search.enabled",
            status_code=503,
            code="web_search_disabled",
        )
    selected = str(engine or "auto").strip().lower()
    if selected in {"duck", "ddg"}:
        selected = "duckduckgo"
    if selected != "auto" and selected not in SUPPORTED_ENGINES:
        raise WebSearchError("不支持的搜索引擎", status_code=400, code="web_search_bad_engine")

    bounded_limit = max(1, min(20, int(limit)))
    params: Dict[str, Any] = {
        "text": query.strip(),
        "limit": bounded_limit,
        "lang": str(section.get("lang") or "zh-CN"),
        "region": str(section.get("region") or "CN"),
        "format": "json",
    }
    if selected == "auto":
        params.update(
            {
                "engines": ",".join(_engine_list(section)),
                "mode": str(section.get("mode") or "balanced"),
                "dedupe": "true",
                "merge": "true",
            }
        )
        path = "/mega/search"
    else:
        path = f"/{'duck' if selected == 'duckduckgo' else selected}/search"

    url = f"{_base_url(section)}{path}?{urllib.parse.urlencode(params)}"
    data = _request_json(url, section=section, timeout=_timeout(section))
    if not isinstance(data, dict):
        raise WebSearchError("OpenSERP 返回格式不正确", code="web_search_invalid_response")

    normalized: List[Dict[str, Any]] = []
    seen = set()
    for item in data.get("results") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("type") or "organic").lower() != "organic":
            continue
        url_value = _normalize_url(item.get("url"))
        if not url_value or url_value in seen:
            continue
        seen.add(url_value)
        normalized.append(
            {
                "title": str(item.get("title") or url_value).strip(),
                "url": url_value,
                "display_url": str(item.get("display_url") or item.get("domain") or "").strip(),
                "domain": str(item.get("domain") or "").strip(),
                "snippet": clean_text(str(item.get("snippet") or ""))[:1000],
                "engine": str(item.get("engine") or selected).strip(),
                "rank": int(item.get("rank") or len(normalized) + 1),
            }
        )
        if len(normalized) >= bounded_limit:
            break

    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    return {
        "results": normalized,
        "meta": {
            "took_ms": meta.get("took_ms"),
            "engines_failed": list(meta.get("engines_failed") or []),
            "version": meta.get("version"),
        },
    }


def extract_web_page(cfg: Dict[str, Any], url: str, *, timeout: Optional[float] = None) -> Dict[str, Any]:
    """Use OpenSERP's browser-capable extractor to turn one URL into Markdown."""
    from src.web_loader import validate_url

    section = _section(cfg)
    if not is_enabled(cfg) or not _truthy(section.get("extract_enabled"), True):
        raise WebSearchError("OpenSERP 正文提取未启用", status_code=503, code="web_extract_disabled")
    parsed = validate_url(url, allow_private=bool(((cfg.get("document_loader") or {}).get("url") or {}).get("allow_private", False)))
    request_timeout = max(_timeout(section), float(timeout or 0))
    endpoint = f"{_base_url(section)}/extract"
    data = _request_json(
        endpoint,
        section=section,
        timeout=request_timeout,
        payload={
            "url": urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, parsed.query, "")),
            "mode": str(section.get("extract_mode") or "auto"),
            "clean": True,
            "preserve_structure": True,
            "lang": str(section.get("lang") or "zh-CN"),
        },
    )
    if not isinstance(data, dict):
        raise WebSearchError("OpenSERP 正文提取返回格式不正确", code="web_extract_invalid_response")
    text = str(data.get("markdown") or data.get("text") or "").strip()
    if not text:
        raise WebSearchError("OpenSERP 未能从页面提取正文", code="web_extract_empty")
    url_cfg = (cfg.get("document_loader") or {}).get("url") or {}
    max_chars = max(1, int(url_cfg.get("max_chars", 200000)))
    if len(text) > max_chars:
        text = text[:max_chars]
    final_url = _normalize_url(data.get("url")) or _normalize_url(data.get("canonical")) or url
    validate_url(
        final_url,
        allow_private=bool(((cfg.get("document_loader") or {}).get("url") or {}).get("allow_private", False)),
    )
    return {
        "url": url,
        "final_url": final_url,
        "title": str(data.get("title") or urllib.parse.urlsplit(final_url).hostname or "网页").strip(),
        "text": text,
        "chars": str(len(text)),
        "extractor": "openserp",
    }


def fetch_page_for_ingest(
    cfg: Dict[str, Any],
    url: str,
    *,
    timeout: float,
    max_bytes: int,
    allow_private: bool,
    max_chars: int,
) -> Dict[str, Any]:
    """Use the SSRF-guarded loader first and render with OpenSERP only when needed."""
    from src.web_loader import WebFetchError, fetch_and_extract

    section = _section(cfg)
    can_render = is_enabled(cfg) and _truthy(section.get("extract_enabled"), True)
    try:
        page = fetch_and_extract(
            url,
            timeout=timeout,
            max_bytes=max_bytes,
            allow_private=allow_private,
            max_chars=max_chars,
        ) | {"extractor": "builtin"}
    except WebFetchError as exc:
        # Redirect rejections and network failures must stay rejected. Browser
        # extraction is only a recovery path for public pages whose HTML had no
        # usable body, or for a public non-HTML resource such as a PDF.
        recoverable = (
            "未能从该页面提取到正文" in str(exc)
            or "不支持的内容类型" in str(exc)
            or "页面传输提前结束且没有收到正文" in str(exc)
        )
        if not can_render or not recoverable:
            raise
        try:
            return extract_web_page(cfg, url, timeout=timeout)
        except Exception as render_exc:  # noqa: BLE001 - preserve the original safe failure
            logger.warning("OpenSERP 正文提取失败: %s", render_exc)
            raise exc from render_exc

    min_chars = max(1, int(section.get("extract_min_chars", 200) or 200))
    if can_render and len(page.get("text") or "") < min_chars:
        try:
            rendered = extract_web_page(cfg, url, timeout=timeout)
            if len(rendered.get("text") or "") > len(page.get("text") or ""):
                return rendered
        except Exception as exc:  # noqa: BLE001 - the static page remains usable
            logger.warning("OpenSERP 正文提取失败，保留内置结果: %s", exc)
    return page


def service_status(cfg: Dict[str, Any]) -> Dict[str, Any]:
    section = _section(cfg)
    enabled = is_enabled(cfg)
    result: Dict[str, Any] = {
        "enabled": enabled,
        "provider": "openserp",
        "base_url": _base_url(section),
        "engines": _engine_list(section),
    }
    if not enabled:
        result.update({"available": False, "status": "disabled"})
        return result
    try:
        data = _request_json(
            f"{_base_url(section)}/health",
            section=section,
            timeout=min(_timeout(section), 5.0),
        )
        result.update(
            {
                "available": True,
                "status": str((data or {}).get("status") or "healthy"),
            }
        )
    except WebSearchError as exc:
        result.update({"available": False, "status": "unavailable", "error": str(exc)})
    return result


__all__ = [
    "SUPPORTED_ENGINES",
    "WebSearchError",
    "extract_web_page",
    "fetch_page_for_ingest",
    "is_enabled",
    "normalize_result_url",
    "search_web",
    "service_status",
]
