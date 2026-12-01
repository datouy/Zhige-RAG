"""Document ACL template helpers and metadata application."""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable


_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def normalize_acl(value: Any) -> str:
    """Normalize a comma-separated ACL and reject ambiguous control input."""
    raw = str(value or "").strip()
    if raw == "*":
        return "*"
    entries = []
    seen = set()
    for item in raw.split(","):
        entry = item.strip()
        if not entry:
            continue
        if _CONTROL_RE.search(entry) or len(entry) > 100:
            raise ValueError("ACL 分组包含控制字符或长度超过 100")
        if entry == "*":
            return "*"
        if entry not in seen:
            seen.add(entry)
            entries.append(entry)
    if not entries:
        raise ValueError("ACL 至少需要一个可见分组；全员可见请使用 *")
    result = ",".join(entries)
    if len(result) > 512:
        raise ValueError("ACL 内容超过 512 个字符")
    return result


def apply_acl_template(
    items: Iterable[Any],
    policy: Dict[str, Any],
) -> int:
    """Override parsed document/chunk metadata with an explicit ACL template."""
    acl = normalize_acl(policy.get("acl"))
    department = str(policy.get("department") or "").strip()
    template_id = str(policy.get("id") or "").strip()
    template_name = str(policy.get("name") or "").strip()
    count = 0
    for item in items:
        metadata = getattr(item, "metadata", None)
        if metadata is None:
            continue
        metadata["acl"] = acl
        metadata["department"] = department
        metadata["acl_template_id"] = template_id
        metadata["acl_template_name"] = template_name
        count += 1
    return count


__all__ = ["apply_acl_template", "normalize_acl"]
