"""Raw-upload storage with local/RWX and S3-compatible backends."""
from __future__ import annotations

import os
import re
import uuid
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

from src.utils import ensure_dir, resolve_path


class RawStorageError(RuntimeError):
    """A raw object could not be stored or read."""


class RawObjectMissing(RawStorageError):
    """The requested raw object does not exist."""


@dataclass(frozen=True)
class MaterializedRawFile:
    path: Path
    temporary: bool = False


def _local_part(value: str, default: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "")).strip("._-")
    return clean[:80] or default


def _validated_filename(filename: Any) -> str:
    """Keep the caller's display name while rejecting path-like object names."""
    name = str(filename or "")
    if not name or name in {".", ".."} or "/" in name or "\\" in name:
        raise RawStorageError("原始文件名不合法")
    return name


def _object_name(filename: str, *, unique: bool) -> str:
    name = _validated_filename(filename)
    if not unique:
        return name

    # A job must keep referencing the exact bytes that were uploaded. Reusing
    # ``user/kb/filename`` lets a later upload replace the source before an
    # already queued worker parses it. Keep the deterministic form for legacy
    # lookup, but use an immutable object name for every new upload.
    path = Path(name)
    stem = _local_part(path.stem, "file")[:72]
    suffix = re.sub(r"[^A-Za-z0-9.]", "", path.suffix.lower())[:16]
    return f"{stem}-{uuid.uuid4().hex}{suffix}"


def parse_raw_storage_history(raw: Any) -> list[str]:
    """Return a bounded, de-duplicated list of superseded object keys."""
    if isinstance(raw, list):
        values = raw
    else:
        try:
            values = json.loads(str(raw or "[]"))
        except (TypeError, ValueError):
            values = []
    if not isinstance(values, list):
        return []
    return list(
        dict.fromkeys(
            str(value).strip()
            for value in values
            if str(value).strip()
        )
    )


def merge_raw_storage_history(
    raw: Any,
    previous_key: Any,
    current_key: Any,
    *,
    limit: int = 1000,
) -> str:
    """Record a replaced object while keeping the current key out of history."""
    current = str(current_key or "").strip()
    previous = str(previous_key or "").strip()
    history = parse_raw_storage_history(raw)
    if previous and previous != current:
        history.append(previous)
    history = [
        key for key in dict.fromkeys(history) if key and key != current
    ][-max(1, int(limit)):]
    return json.dumps(history, ensure_ascii=False, separators=(",", ":"))


def stream_to_path(file: Any, destination: Path, max_bytes: int) -> int:
    """Atomically stream an upload to a local file and enforce a size cap."""
    from fastapi import HTTPException

    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.part")
    size = 0
    try:
        with open(partial, "wb") as out:
            while True:
                chunk = file.file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"文件超过大小上限（{max_bytes // (1024 * 1024)} MB）",
                    )
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        os.replace(partial, destination)
    except Exception:
        partial.unlink(missing_ok=True)
        raise
    return size


class LocalRawStorage:
    backend = "filesystem"

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()

    @property
    def is_remote(self) -> bool:
        return False

    def key_for(
        self, user_id: str, kb_id: str, filename: str, *, unique: bool = False
    ) -> str:
        name = _object_name(filename, unique=unique)
        return "/".join(
            (
                _local_part(user_id, "user"),
                _local_part(kb_id, "kb"),
                name,
            )
        )

    def _path(self, key: str) -> Path:
        path = (self.root / Path(key)).resolve()
        if not path.is_relative_to(self.root):
            raise RawStorageError("原始文件路径不合法")
        return path

    def save_upload(
        self,
        file: Any,
        key: str,
        max_bytes: int,
    ) -> None:
        path = self._path(key)
        ensure_dir(path.parent)
        stream_to_path(file, path, max_bytes)

    def materialize(self, key: str) -> MaterializedRawFile:
        path = self._path(key)
        if not path.is_file():
            raise RawObjectMissing("原始文件不存在")
        return MaterializedRawFile(path=path, temporary=False)

    def cleanup(self, materialized: MaterializedRawFile) -> None:
        if materialized.temporary:
            materialized.path.unlink(missing_ok=True)

    def delete(self, key: str) -> bool:
        path = self._path(key)
        if not path.is_file():
            return False
        path.unlink()
        return True

    def health_check(self) -> Dict[str, Any]:
        ensure_dir(self.root)
        probe = self.root / f".health-{uuid.uuid4().hex}"
        try:
            probe.write_bytes(b"ok")
        finally:
            probe.unlink(missing_ok=True)
        return {"status": "connected", "backend": self.backend}


class S3RawStorage:
    backend = "s3"

    def __init__(
        self,
        *,
        bucket: str,
        prefix: str = "",
        endpoint_url: Optional[str] = None,
        region: str = "us-east-1",
        access_key: str = "",
        secret_key: str = "",
        session_token: str = "",
        staging_root: str | Path = "data/.raw-storage-staging",
        client: Any = None,
    ) -> None:
        if not bucket:
            raise RawStorageError("RAW_STORAGE_MODE=s3 时必须配置 RAW_STORAGE_S3_BUCKET")
        self.bucket = str(bucket)
        self.prefix = str(prefix or "").strip("/")
        self.endpoint_url = endpoint_url or None
        self.region = region
        self.access_key = access_key
        self.secret_key = secret_key
        self.session_token = session_token
        self.staging_root = Path(staging_root).resolve()
        self._client = client

    @property
    def is_remote(self) -> bool:
        return True

    def key_for(
        self, user_id: str, kb_id: str, filename: str, *, unique: bool = False
    ) -> str:
        name = _object_name(filename, unique=unique)
        parts = [
            self.prefix,
            _local_part(user_id, "user"),
            _local_part(kb_id, "kb"),
            name,
        ]
        return "/".join(part for part in parts if part)

    def _get_client(self):
        if self._client is not None:
            return self._client
        try:
            import boto3
        except ImportError as exc:
            raise RawStorageError("S3 原始存储需要安装 boto3") from exc
        kwargs: Dict[str, Any] = {"region_name": self.region}
        if self.endpoint_url:
            kwargs["endpoint_url"] = self.endpoint_url
        if self.access_key and self.secret_key:
            kwargs["aws_access_key_id"] = self.access_key
            kwargs["aws_secret_access_key"] = self.secret_key
            if self.session_token:
                kwargs["aws_session_token"] = self.session_token
        self._client = boto3.client("s3", **kwargs)
        return self._client

    def save_upload(
        self,
        file: Any,
        key: str,
        max_bytes: int,
    ) -> None:
        ensure_dir(self.staging_root)
        staging = self.staging_root / f"upload-{uuid.uuid4().hex}{Path(key).suffix}"
        try:
            stream_to_path(file, staging, max_bytes)
            self._get_client().upload_file(str(staging), self.bucket, key)
        finally:
            staging.unlink(missing_ok=True)

    def materialize(self, key: str) -> MaterializedRawFile:
        ensure_dir(self.staging_root)
        destination = self.staging_root / f"read-{uuid.uuid4().hex}{Path(key).suffix}"
        try:
            self._get_client().download_file(self.bucket, key, str(destination))
        except Exception as exc:
            destination.unlink(missing_ok=True)
            response = getattr(exc, "response", None)
            code = str(
                ((response.get("Error") or {}).get("Code"))
                if isinstance(response, dict)
                else ""
            )
            if code in {"404", "NoSuchKey", "NotFound"}:
                raise RawObjectMissing("原始文件不存在") from exc
            raise RawStorageError(f"读取 S3 原始文件失败: {exc}") from exc
        return MaterializedRawFile(path=destination, temporary=True)

    def cleanup(self, materialized: MaterializedRawFile) -> None:
        if materialized.temporary:
            materialized.path.unlink(missing_ok=True)

    def delete(self, key: str) -> bool:
        client = self._get_client()
        try:
            client.head_object(Bucket=self.bucket, Key=key)
        except Exception as exc:
            response = getattr(exc, "response", None)
            code = str(
                ((response.get("Error") or {}).get("Code"))
                if isinstance(response, dict)
                else ""
            )
            if code in {"404", "NoSuchKey", "NotFound"}:
                return False
            raise RawStorageError(f"检查 S3 原始文件失败: {exc}") from exc
        client.delete_object(Bucket=self.bucket, Key=key)
        return True

    def health_check(self) -> Dict[str, Any]:
        """Verify that credentials can reach the configured bucket."""
        try:
            self._get_client().head_bucket(Bucket=self.bucket)
        except Exception as exc:
            raise RawStorageError(f"S3 原始存储连接失败: {exc}") from exc
        return {"status": "connected", "backend": self.backend}


def build_raw_storage(cfg: Dict[str, Any], *, client: Any = None):
    mode = os.getenv("RAW_STORAGE_MODE", "local").strip().lower()
    if mode in {"s3", "minio", "object", "object-storage", "object_storage"}:
        return S3RawStorage(
            bucket=os.getenv("RAW_STORAGE_S3_BUCKET", "").strip(),
            prefix=os.getenv("RAW_STORAGE_S3_PREFIX", "raw"),
            endpoint_url=os.getenv("RAW_STORAGE_S3_ENDPOINT", "").strip() or None,
            region=os.getenv("RAW_STORAGE_S3_REGION", "us-east-1"),
            access_key=os.getenv("RAW_STORAGE_S3_ACCESS_KEY", "").strip(),
            secret_key=os.getenv("RAW_STORAGE_S3_SECRET_KEY", "").strip(),
            session_token=os.getenv("RAW_STORAGE_S3_SESSION_TOKEN", "").strip(),
            staging_root=os.getenv(
                "RAW_STORAGE_S3_STAGING_DIR", "data/.raw-storage-staging"
            ),
            client=client,
        )
    root = resolve_path((cfg.get("paths") or {}).get("raw_docs", "data/raw"))
    return LocalRawStorage(root)


__all__ = [
    "LocalRawStorage",
    "MaterializedRawFile",
    "RawObjectMissing",
    "RawStorageError",
    "S3RawStorage",
    "build_raw_storage",
    "merge_raw_storage_history",
    "parse_raw_storage_history",
    "stream_to_path",
]
