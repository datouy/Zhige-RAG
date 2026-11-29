"""Incremental Feishu/Lark wiki document connector."""
from __future__ import annotations

from typing import Any, Dict, List

from .base import (
    ConnectorBatch,
    ConnectorConfigError,
    ConnectorRemoteError,
    RemoteFile,
    flat_source_name,
    request_json,
)


class FeishuConnector:
    kind = "feishu"

    def __init__(self, config: Dict[str, Any]) -> None:
        self.app_id = str(config.get("app_id") or "").strip()
        self.app_secret = str(config.get("app_secret") or "").strip()
        if not self.app_id or not self.app_secret:
            raise ConnectorConfigError("缺少配置：app_id、app_secret")
        raw_spaces = config.get("space_ids")
        if not raw_spaces and config.get("space_id"):
            raw_spaces = [config.get("space_id")]
        self.space_ids = [str(item).strip() for item in (raw_spaces or []) if str(item).strip()]
        self.api_url = str(config.get("api_url") or "https://open.feishu.cn").rstrip("/")
        self.max_documents = max(1, min(500, int(config.get("max_documents", 100) or 100)))
        self.timeout = max(5.0, min(120.0, float(config.get("timeout", 30) or 30)))
        self._token = ""

    def _access_token(self) -> str:
        if self._token:
            return self._token
        payload = request_json(
            f"{self.api_url}/open-apis/auth/v3/tenant_access_token/internal",
            payload={"app_id": self.app_id, "app_secret": self.app_secret},
            timeout=self.timeout,
        )
        token = str(payload.get("tenant_access_token") or "") if isinstance(payload, dict) else ""
        if not token:
            raise ConnectorRemoteError("无法获取 Feishu tenant_access_token")
        self._token = token
        return token

    def _headers(self) -> Dict[str, str]:
        return {"Authorization": f"Bearer {self._access_token()}"}

    def _get(self, path: str) -> Dict[str, Any]:
        payload = request_json(
            f"{self.api_url}{path}",
            headers=self._headers(),
            timeout=self.timeout,
        )
        if not isinstance(payload, dict) or int(payload.get("code", 0) or 0) != 0:
            detail = payload.get("msg") if isinstance(payload, dict) else ""
            raise ConnectorRemoteError(f"Feishu API 失败：{detail or 'unknown'}")
        return payload

    def _list_spaces(self) -> List[Dict[str, Any]]:
        if self.space_ids:
            return [{"space_id": item} for item in self.space_ids]
        output: List[Dict[str, Any]] = []
        page_token = ""
        while True:
            query = "/open-apis/wiki/v2/spaces?page_size=50"
            if page_token:
                query += f"&page_token={page_token}"
            payload = self._get(query)
            data = payload.get("data") or {}
            output.extend(item for item in data.get("items") or [] if isinstance(item, dict))
            page_token = str(data.get("page_token") or "")
            if not data.get("has_more") or not page_token:
                break
        return output

    def _list_nodes(self, space_id: str) -> List[Dict[str, Any]]:
        output: List[Dict[str, Any]] = []
        page_token = ""
        while len(output) < self.max_documents:
            query = f"/open-apis/wiki/v2/spaces/{space_id}/nodes?page_size=50"
            if page_token:
                query += f"&page_token={page_token}"
            payload = self._get(query)
            data = payload.get("data") or {}
            output.extend(item for item in data.get("items") or [] if isinstance(item, dict))
            page_token = str(data.get("page_token") or "")
            if not data.get("has_more") or not page_token:
                break
        return output[: self.max_documents]

    def _raw_content(self, object_token: str) -> str:
        payload = self._get(
            f"/open-apis/docx/v1/documents/{object_token}/raw_content?lang=0"
        )
        return str((payload.get("data") or {}).get("content") or "")

    def sync(self, state: Dict[str, Any], force: bool = False) -> ConnectorBatch:
        previous = state.get("files") if isinstance(state.get("files"), dict) else {}
        spaces = self._list_spaces()
        current: Dict[str, Dict[str, Any]] = {}
        changed: List[RemoteFile] = []
        skipped = 0
        for space in spaces:
            space_id = str(space.get("space_id") or "")
            if not space_id:
                continue
            for node in self._list_nodes(space_id):
                object_token = str(node.get("obj_token") or node.get("node_token") or "")
                object_type = str(node.get("obj_type") or "")
                title = str(node.get("title") or object_token)
                if not object_token or object_type != "docx":
                    skipped += 1
                    continue
                edit_time = str(node.get("obj_edit_time") or node.get("node_edit_time") or "")
                source = flat_source_name("feishu", object_token, title, ".md")
                current[object_token] = {"source": source, "edit_time": edit_time}
                old = previous.get(object_token) if isinstance(previous.get(object_token), dict) else {}
                if not force and old.get("edit_time") == edit_time and old.get("source") == source:
                    continue
                content = self._raw_content(object_token)
                if not content.strip():
                    skipped += 1
                    continue
                document = f"# {title}\n\n{content.strip()}\n"
                changed.append(
                    RemoteFile(
                        source=source,
                        content=document.encode("utf-8"),
                        title=title,
                        remote_id=object_token,
                        modified_at=edit_time or None,
                        metadata={"space_id": space_id, "object_token": object_token, "object_type": object_type},
                    )
                )
                if len(current) >= self.max_documents:
                    break
            if len(current) >= self.max_documents:
                break
        previous_sources = {
            str(item.get("source") or "")
            for item in previous.values()
            if isinstance(item, dict)
        }
        current_sources = {item["source"] for item in current.values()}
        complete = len(current) < self.max_documents
        return ConnectorBatch(
            changed=changed,
            deleted_sources=sorted(previous_sources - current_sources) if complete else [],
            state={"files": current, "complete": complete},
            skipped=skipped,
            complete=complete,
        )
