"""Incremental Confluence page connector."""
from __future__ import annotations

import base64
import html
from typing import Any, Dict, List
from urllib.parse import urlencode

from .base import (
    ConnectorBatch,
    ConnectorConfigError,
    ConnectorRemoteError,
    RemoteFile,
    flat_source_name,
    request_json,
)


class ConfluenceConnector:
    kind = "confluence"

    def __init__(self, config: Dict[str, Any]) -> None:
        self.base_url = str(config.get("base_url") or "").rstrip("/")
        self.space = str(config.get("space") or "").strip()
        self.username = str(config.get("username") or "").strip()
        self.api_token = str(config.get("api_token") or "").strip()
        self.bearer_token = str(config.get("bearer_token") or "").strip()
        if not self.base_url or not self.space:
            raise ConnectorConfigError("缺少配置：base_url、space")
        if not self.bearer_token and not (self.username and self.api_token):
            raise ConnectorConfigError("需要 bearer_token 或 username + api_token")
        self.max_pages = max(1, min(500, int(config.get("max_pages", 100) or 100)))
        self.timeout = max(5.0, min(120.0, float(config.get("timeout", 30) or 30)))

    def _headers(self) -> Dict[str, str]:
        if self.bearer_token:
            return {"Authorization": f"Bearer {self.bearer_token}"}
        raw = f"{self.username}:{self.api_token}".encode("utf-8")
        return {"Authorization": "Basic " + base64.b64encode(raw).decode("ascii")}

    def _list_pages(self) -> List[Dict[str, Any]]:
        pages: List[Dict[str, Any]] = []
        start = 0
        limit = 100
        while len(pages) < self.max_pages:
            query = urlencode(
                {
                    "spaceKey": self.space,
                    "type": "page",
                    "status": "current",
                    "start": start,
                    "limit": min(limit, self.max_pages - len(pages)),
                    "expand": "body.storage,version",
                }
            )
            payload = request_json(
                f"{self.base_url}/rest/api/content?{query}",
                headers=self._headers(),
                timeout=self.timeout,
            )
            rows = payload.get("results") if isinstance(payload, dict) else None
            if not isinstance(rows, list):
                raise ConnectorRemoteError("Confluence 返回结构异常")
            pages.extend(row for row in rows if isinstance(row, dict))
            if len(rows) < limit:
                break
            start += len(rows)
        return pages[: self.max_pages]

    def sync(self, state: Dict[str, Any], force: bool = False) -> ConnectorBatch:
        previous = state.get("files") if isinstance(state.get("files"), dict) else {}
        pages = self._list_pages()
        current: Dict[str, Dict[str, Any]] = {}
        changed: List[RemoteFile] = []
        for page in pages:
            page_id = str(page.get("id") or "")
            title = str(page.get("title") or page_id)
            if not page_id:
                continue
            version = str((page.get("version") or {}).get("number") or "")
            source = flat_source_name("confluence", page_id, title, ".html")
            current[page_id] = {"source": source, "version": version}
            old = previous.get(page_id) if isinstance(previous.get(page_id), dict) else {}
            if not force and old.get("version") == version and old.get("source") == source:
                continue
            storage = ((page.get("body") or {}).get("storage") or {}).get("value") or ""
            document = (
                "<!doctype html><html><head><meta charset='utf-8'>"
                f"<title>{html.escape(title)}</title></head><body>"
                f"<h1>{html.escape(title)}</h1>{storage}</body></html>"
            )
            changed.append(
                RemoteFile(
                    source=source,
                    content=document.encode("utf-8"),
                    title=title,
                    remote_id=page_id,
                    modified_at=str((page.get("version") or {}).get("when") or "") or None,
                    metadata={"space": self.space, "page_id": page_id, "version": version},
                )
            )
        previous_sources = {
            str(item.get("source") or "")
            for item in previous.values()
            if isinstance(item, dict)
        }
        current_sources = {item["source"] for item in current.values()}
        complete = len(pages) < self.max_pages
        return ConnectorBatch(
            changed=changed,
            deleted_sources=sorted(previous_sources - current_sources) if complete else [],
            state={"files": current, "complete": complete},
            complete=complete,
        )
