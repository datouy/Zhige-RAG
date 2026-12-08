"""Shared connector types and bounded HTTP helpers."""
from __future__ import annotations

import hashlib
import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional


SUPPORTED_REMOTE_EXTENSIONS = {
    ".pdf",
    ".docx",
    ".md",
    ".markdown",
    ".txt",
    ".csv",
    ".html",
    ".htm",
    ".xlsx",
    ".pptx",
}


class ConnectorConfigError(ValueError):
    pass


class ConnectorRemoteError(RuntimeError):
    pass


@dataclass
class RemoteFile:
    source: str
    content: bytes
    title: str
    remote_id: str
    modified_at: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ConnectorBatch:
    changed: List[RemoteFile] = field(default_factory=list)
    deleted_sources: List[str] = field(default_factory=list)
    state: Dict[str, Any] = field(default_factory=dict)
    skipped: int = 0
    complete: bool = True


def require_config(config: Dict[str, Any], *keys: str) -> None:
    missing = [key for key in keys if not str(config.get(key) or "").strip()]
    if missing:
        raise ConnectorConfigError("缺少配置：" + "、".join(missing))


def flat_source_name(prefix: str, remote_id: str, title: str, suffix: str) -> str:
    ext = suffix.lower()
    if not ext.startswith("."):
        ext = "." + ext
    stem = re.sub(r'[\\/:*?"<>|\r\n\t]+', "-", title or "document")
    stem = re.sub(r"\s+", "-", stem).strip(" .-")
    stem = stem[:80] or "document"
    digest = hashlib.sha1(str(remote_id).encode("utf-8")).hexdigest()[:8]
    return f"{prefix}-{stem}-{digest}{ext}"


def extension_allowed(path: str, configured: Optional[List[str]] = None) -> bool:
    allowed = {
        str(item).lower() if str(item).startswith(".") else f".{str(item).lower()}"
        for item in (configured or SUPPORTED_REMOTE_EXTENSIONS)
    }
    return Path(path).suffix.lower() in allowed


def iso_utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _request(
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    data: Optional[bytes] = None,
    method: str = "GET",
    timeout: float = 30.0,
    max_bytes: int = 20 * 1024 * 1024,
) -> bytes:
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={"User-Agent": "Zhige-Connector/1.0", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read(max_bytes + 1)
            if len(payload) > max_bytes:
                raise ConnectorRemoteError(f"远程文件超过 {max_bytes} 字节上限")
            return payload
    except urllib.error.HTTPError as exc:
        detail = exc.read(500).decode("utf-8", errors="replace")
        raise ConnectorRemoteError(f"远程接口 HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise ConnectorRemoteError(f"远程接口不可达: {exc.reason}") from exc


def request_json(
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    payload: Optional[Dict[str, Any]] = None,
    timeout: float = 30.0,
) -> Any:
    body = None
    request_headers = {"Accept": "application/json", **(headers or {})}
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request_headers["Content-Type"] = "application/json"
    raw = _request(
        url,
        headers=request_headers,
        data=body,
        method="POST" if payload is not None else "GET",
        timeout=timeout,
    )
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ConnectorRemoteError("远程接口返回的不是有效 JSON") from exc


def request_bytes(
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    data: Optional[bytes] = None,
    method: str = "GET",
    timeout: float = 30.0,
    max_bytes: int = 20 * 1024 * 1024,
) -> bytes:
    return _request(
        url,
        headers=headers,
        data=data,
        method=method,
        timeout=timeout,
        max_bytes=max_bytes,
    )
