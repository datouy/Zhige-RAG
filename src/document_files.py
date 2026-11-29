"""Secure lookup of original files for citation preview and download."""
from __future__ import annotations

from pathlib import Path
from typing import Optional


class DocumentFileError(ValueError):
    pass


def find_original_document(
    raw_root: str | Path,
    user_id: str,
    source: str,
) -> Optional[Path]:
    """Find a source file inside one tenant's raw workspace only."""
    source = str(source or "").strip()
    if not source or "://" in source:
        return None
    name = Path(source).name
    if not name or name != source or name in {".", ".."}:
        raise DocumentFileError("文档来源名称不合法")

    user_scope = (Path(raw_root).resolve() / user_id[:8]).resolve()
    if not user_scope.exists():
        return None
    direct = (user_scope / name).resolve()
    if direct.is_relative_to(user_scope) and direct.is_file():
        return direct

    candidates = [
        path.resolve()
        for path in user_scope.rglob(name)
        if path.is_file() and path.resolve().is_relative_to(user_scope)
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda path: path.stat().st_mtime)
