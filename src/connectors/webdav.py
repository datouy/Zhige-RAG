"""Incremental WebDAV document connector."""
from __future__ import annotations

import base64
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import unquote, urljoin, urlparse

from .base import (
    ConnectorBatch,
    ConnectorConfigError,
    ConnectorRemoteError,
    RemoteFile,
    extension_allowed,
    flat_source_name,
    request_bytes,
)


_PROPFIND_BODY = b"""<?xml version="1.0" encoding="utf-8"?>
<d:propfind xmlns:d="DAV:"><d:prop>
<d:displayname/><d:getcontentlength/><d:getlastmodified/><d:getetag/>
<d:resourcetype/>
</d:prop></d:propfind>"""


class WebDAVConnector:
    kind = "webdav"

    def __init__(self, config: Dict[str, Any]) -> None:
        self.base_url = str(config.get("base_url") or "").strip().rstrip("/")
        if not self.base_url or urlparse(self.base_url).scheme not in {"http", "https"}:
            raise ConnectorConfigError("WebDAV base_url 必须是 http(s) 地址")
        self.root_path = str(config.get("path") or "").strip().strip("/")
        self.username = str(config.get("username") or "").strip()
        self.password = str(config.get("password") or "")
        self.token = str(config.get("token") or "").strip()
        self.max_files = max(1, min(500, int(config.get("max_files", 100) or 100)))
        self.max_bytes = max(1, min(100, int(config.get("max_mb", 20) or 20))) * 1024 * 1024
        self.max_depth = max(1, min(12, int(config.get("max_depth", 6) or 6)))
        self.timeout = max(5.0, min(120.0, float(config.get("timeout", 30) or 30)))
        self.extensions = config.get("extensions") or None

    def _root_url(self) -> str:
        return f"{self.base_url}/{self.root_path}".rstrip("/") + "/"

    def _headers(self) -> Dict[str, str]:
        headers = {
            "Depth": "1",
            "Content-Type": "application/xml; charset=utf-8",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        elif self.username:
            raw = f"{self.username}:{self.password}".encode("utf-8")
            headers["Authorization"] = "Basic " + base64.b64encode(raw).decode("ascii")
        return headers

    def _inside_root(self, url: str) -> bool:
        root = urlparse(self._root_url())
        candidate = urlparse(url)
        return (
            candidate.scheme == root.scheme
            and candidate.netloc == root.netloc
            and candidate.path.startswith(root.path)
        )

    def _propfind(self, url: str) -> List[Dict[str, Any]]:
        raw = request_bytes(
            url,
            method="PROPFIND",
            data=_PROPFIND_BODY,
            headers=self._headers(),
            timeout=self.timeout,
            max_bytes=4 * 1024 * 1024,
        )
        try:
            root = ET.fromstring(raw)
        except ET.ParseError as exc:
            raise ConnectorRemoteError("WebDAV PROPFIND 返回无效 XML") from exc
        entries: List[Dict[str, Any]] = []
        for response in root.findall(".//{DAV:}response"):
            href = str(response.findtext("{DAV:}href") or "").strip()
            if not href:
                continue
            absolute = urljoin(url, unquote(href))
            is_collection = response.find(".//{DAV:}resourcetype/{DAV:}collection") is not None
            size_text = str(response.findtext(".//{DAV:}getcontentlength") or "")
            entries.append(
                {
                    "url": absolute,
                    "name": str(response.findtext(".//{DAV:}displayname") or Path(absolute).name),
                    "etag": str(response.findtext(".//{DAV:}getetag") or "").strip('"'),
                    "modified": response.findtext(".//{DAV:}getlastmodified"),
                    "size": int(size_text) if size_text.isdigit() else 0,
                    "collection": is_collection,
                }
            )
        return entries

    def _list_files(self) -> tuple[List[Dict[str, Any]], bool]:
        root_url = self._root_url()
        queue: List[tuple[str, int]] = [(root_url, 0)]
        visited: set[str] = set()
        files: List[Dict[str, Any]] = []
        complete = True
        while queue and len(files) < self.max_files:
            current, depth = queue.pop(0)
            if current in visited:
                continue
            visited.add(current)
            for entry in self._propfind(current):
                if not self._inside_root(entry["url"]):
                    continue
                if entry["collection"]:
                    normalized = entry["url"].rstrip("/") + "/"
                    if depth < self.max_depth and normalized not in visited:
                        queue.append((normalized, depth + 1))
                    continue
                if not extension_allowed(entry["url"], self.extensions):
                    continue
                files.append(entry)
                if len(files) >= self.max_files:
                    complete = not queue
                    break
        return files, complete

    def sync(self, state: Dict[str, Any], force: bool = False) -> ConnectorBatch:
        previous = state.get("files") if isinstance(state.get("files"), dict) else {}
        files, listing_complete = self._list_files()
        current: Dict[str, Dict[str, Any]] = {}
        changed: List[RemoteFile] = []
        for item in files:
            path = urlparse(item["url"]).path
            title = Path(path).stem or item["name"]
            suffix = Path(path).suffix
            source = flat_source_name("webdav", item["url"], title, suffix)
            fingerprint = f"{item['etag']}|{item['size']}|{item.get('modified') or ''}"
            current[item["url"]] = {"source": source, "fingerprint": fingerprint}
            old = previous.get(item["url"]) if isinstance(previous.get(item["url"]), dict) else {}
            if not force and old.get("fingerprint") == fingerprint and old.get("source") == source:
                continue
            content = request_bytes(
                item["url"],
                headers=self._headers(),
                timeout=self.timeout,
                max_bytes=self.max_bytes,
            )
            changed.append(
                RemoteFile(
                    source=source,
                    content=content,
                    title=title,
                    remote_id=item["url"],
                    modified_at=str(item.get("modified") or "") or None,
                    metadata={"webdav_url": item["url"], "etag": item["etag"]},
                )
            )
        previous_sources = {
            str(value.get("source") or "")
            for value in previous.values()
            if isinstance(value, dict)
        }
        current_sources = {value["source"] for value in current.values()}
        return ConnectorBatch(
            changed=changed,
            deleted_sources=(
                sorted(previous_sources - current_sources) if listing_complete else []
            ),
            state={"files": current, "complete": listing_complete},
            complete=listing_complete,
        )


__all__ = ["WebDAVConnector"]
