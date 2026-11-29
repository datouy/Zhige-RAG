"""S3-compatible object storage connector with ETag-based increments."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from .base import (
    ConnectorBatch,
    ConnectorConfigError,
    ConnectorRemoteError,
    RemoteFile,
    extension_allowed,
    flat_source_name,
)


class S3Connector:
    kind = "s3"

    def __init__(self, config: Dict[str, Any]) -> None:
        self.bucket = str(config.get("bucket") or "").strip()
        if not self.bucket:
            raise ConnectorConfigError("缺少配置：bucket")
        self.prefix = str(config.get("prefix") or "").lstrip("/")
        self.endpoint_url = str(config.get("endpoint_url") or "").strip() or None
        self.region = str(config.get("region") or "us-east-1")
        self.access_key = str(config.get("access_key") or "").strip()
        self.secret_key = str(config.get("secret_key") or "").strip()
        self.session_token = str(config.get("session_token") or "").strip()
        self.max_files = max(1, min(500, int(config.get("max_files", 100) or 100)))
        self.max_bytes = max(1, min(100, int(config.get("max_mb", 20) or 20))) * 1024 * 1024
        self.extensions = config.get("extensions") or None

    def _client(self):
        try:
            import boto3
        except ImportError as exc:
            raise ConnectorRemoteError("S3 连接器需要安装 boto3") from exc
        kwargs: Dict[str, Any] = {"region_name": self.region}
        if self.endpoint_url:
            kwargs["endpoint_url"] = self.endpoint_url
        if self.access_key and self.secret_key:
            kwargs["aws_access_key_id"] = self.access_key
            kwargs["aws_secret_access_key"] = self.secret_key
            if self.session_token:
                kwargs["aws_session_token"] = self.session_token
        return boto3.client("s3", **kwargs)

    def sync(self, state: Dict[str, Any], force: bool = False) -> ConnectorBatch:
        client = self._client()
        paginator = client.get_paginator("list_objects_v2")
        objects: List[Dict[str, Any]] = []
        listing_complete = True
        for page in paginator.paginate(Bucket=self.bucket, Prefix=self.prefix):
            objects.extend(page.get("Contents") or [])
            if len(objects) >= self.max_files * 20:
                listing_complete = False
                break
        previous = state.get("files") if isinstance(state.get("files"), dict) else {}
        current: Dict[str, Dict[str, Any]] = {}
        changed_keys: List[Dict[str, Any]] = []
        for item in objects:
            key = str(item.get("Key") or "")
            if not key or key.endswith("/") or not extension_allowed(key, self.extensions):
                continue
            source = flat_source_name("s3", f"{self.bucket}:{key}", Path(key).stem, Path(key).suffix)
            etag = str(item.get("ETag") or "").strip('"')
            previous_item = previous.get(key) if isinstance(previous.get(key), dict) else {}
            current[key] = {"source": source, "etag": etag}
            if force or not previous_item or previous_item.get("etag") != etag:
                changed_keys.append({"key": key, "source": source, "etag": etag})
            if len(current) >= self.max_files:
                break

        changed: List[RemoteFile] = []
        for item in changed_keys[: self.max_files]:
            response = client.get_object(Bucket=self.bucket, Key=item["key"])
            body = response["Body"].read(self.max_bytes + 1)
            if len(body) > self.max_bytes:
                continue
            changed.append(
                RemoteFile(
                    source=item["source"],
                    content=body,
                    title=item["key"],
                    remote_id=item["key"],
                    modified_at=(
                        response.get("LastModified").isoformat()
                        if response.get("LastModified")
                        else None
                    ),
                    metadata={"bucket": self.bucket, "key": item["key"], "etag": item["etag"]},
                )
            )
        previous_sources = {
            str(item.get("source") or "")
            for item in previous.values()
            if isinstance(item, dict)
        }
        current_sources = {item["source"] for item in current.values()}
        complete = listing_complete and len(current) < self.max_files
        return ConnectorBatch(
            changed=changed,
            deleted_sources=sorted(previous_sources - current_sources) if complete else [],
            state={"files": current, "complete": complete},
            skipped=max(0, len(objects) - len(current)),
            complete=complete,
        )
