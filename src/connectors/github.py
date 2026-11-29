"""Incremental GitHub repository connector."""
from __future__ import annotations

import base64
from pathlib import Path
from typing import Any, Dict
from urllib.parse import quote

from .base import (
    ConnectorBatch,
    ConnectorConfigError,
    ConnectorRemoteError,
    RemoteFile,
    extension_allowed,
    flat_source_name,
    request_json,
)


class GitHubConnector:
    kind = "github"

    def __init__(self, config: Dict[str, Any]) -> None:
        self.repo = str(config.get("repo") or "").strip().strip("/")
        if self.repo.count("/") != 1:
            raise ConnectorConfigError("GitHub repo 必须为 owner/repository")
        self.branch = str(config.get("branch") or "main").strip()
        self.path = str(config.get("path") or "").strip().strip("/")
        self.api_url = str(config.get("api_url") or "https://api.github.com").rstrip("/")
        self.token = str(config.get("token") or "").strip()
        default_files = 100 if self.token else 50
        self.max_files = max(
            1, min(500, int(config.get("max_files", default_files) or default_files))
        )
        self.extensions = config.get("extensions") or None

    def _headers(self) -> Dict[str, str]:
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _in_path(self, path: str) -> bool:
        return not self.path or path == self.path or path.startswith(self.path + "/")

    def _repo_url(self, suffix: str) -> str:
        return f"{self.api_url}/repos/{self.repo}/{suffix}"

    def _head_sha(self) -> str:
        data = request_json(
            self._repo_url(f"git/ref/heads/{quote(self.branch, safe='')}"),
            headers=self._headers(),
        )
        sha = str(((data.get("object") or {}) if isinstance(data, dict) else {}).get("sha") or "")
        if not sha:
            raise ConnectorRemoteError("无法读取 GitHub 分支头提交")
        return sha

    def _list_tree(self, head_sha: str) -> Dict[str, str]:
        data = request_json(
            self._repo_url(f"git/trees/{quote(head_sha, safe='')}?recursive=1"),
            headers=self._headers(),
        )
        files: Dict[str, str] = {}
        for item in data.get("tree") or []:
            path = str(item.get("path") or "")
            if item.get("type") != "blob" or not self._in_path(path):
                continue
            if not extension_allowed(path, self.extensions):
                continue
            files[path] = str(item.get("sha") or "")
            if len(files) >= self.max_files:
                break
        return files

    def _changed_from_compare(self, base_sha: str, head_sha: str) -> Dict[str, str]:
        data = request_json(
            self._repo_url(
                f"compare/{quote(base_sha, safe='')}...{quote(head_sha, safe='')}"
            ),
            headers=self._headers(),
        )
        remote_files = data.get("files") or []
        if len(remote_files) >= 300:
            return self._list_tree(head_sha)
        changed: Dict[str, str] = {}
        for item in remote_files:
            path = str(item.get("filename") or "")
            if (
                item.get("status") == "removed"
                or not self._in_path(path)
                or not extension_allowed(path, self.extensions)
            ):
                continue
            changed[path] = str(item.get("sha") or "")
            if len(changed) >= self.max_files:
                break
        return changed

    def _download(self, path: str, ref: str) -> bytes:
        data = request_json(
            self._repo_url(f"contents/{quote(path, safe='/')}?ref={quote(ref, safe='')}"),
            headers=self._headers(),
        )
        if not isinstance(data, dict) or data.get("type") != "file":
            raise ConnectorRemoteError(f"GitHub 文件类型不受支持：{path}")
        if data.get("encoding") == "base64":
            try:
                return base64.b64decode(str(data.get("content") or ""))
            except Exception as exc:
                raise ConnectorRemoteError(f"GitHub 文件解码失败：{path}") from exc
        raise ConnectorRemoteError(f"GitHub 未返回可下载内容：{path}")

    def sync(self, state: Dict[str, Any], force: bool = False) -> ConnectorBatch:
        head_sha = self._head_sha()
        previous_sha = str(state.get("head_sha") or "")
        previous_files = state.get("files") if isinstance(state.get("files"), dict) else {}
        if previous_sha == head_sha and not force:
            changed_files = {}
            current_files = {
                path: str(item.get("sha") or "")
                for path, item in previous_files.items()
                if isinstance(item, dict)
            }
        elif previous_sha and not force and previous_sha != head_sha:
            changed_files = self._changed_from_compare(previous_sha, head_sha)
            current_files = self._list_tree(head_sha)
        else:
            changed_files = self._list_tree(head_sha)
            current_files = changed_files

        changed = []
        for path, sha in list(changed_files.items())[: self.max_files]:
            source = flat_source_name("github", f"{self.repo}:{path}", Path(path).stem, Path(path).suffix)
            changed.append(
                RemoteFile(
                    source=source,
                    content=self._download(path, head_sha),
                    title=path,
                    remote_id=path,
                    metadata={"repo": self.repo, "branch": self.branch, "path": path, "sha": sha},
                )
            )

        current_sources = {
            str((item or {}).get("source") or "")
            for item in current_files.values()
            if isinstance(item, dict)
        }
        current_files = {
            path: {
                "source": flat_source_name(
                    "github", f"{self.repo}:{path}", Path(path).stem, Path(path).suffix
                ),
                "sha": sha,
            }
            for path, sha in current_files.items()
        }
        current_sources = {item["source"] for item in current_files.values()}
        previous_sources = {
            str(item.get("source") or "")
            for item in previous_files.values()
            if isinstance(item, dict)
        }
        complete = bool(state.get("complete", True)) and len(current_files) < self.max_files
        return ConnectorBatch(
            changed=changed,
            deleted_sources=sorted(previous_sources - current_sources) if complete else [],
            state={"head_sha": head_sha, "files": current_files, "complete": complete},
            complete=complete,
        )
