"""Idempotently provision the initial digital-employee team.

Role JSON files remain the source of truth.  This wrapper provisions each role
through the same audited path as ``provision_digital_employee.py`` and reports
partial failures without hiding successful employees.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.provision_digital_employee import provision


DEFAULT_ROLE_CONFIGS = (
    ROOT / "config" / "digital_employees" / "product_manager.json",
    ROOT / "config" / "digital_employees" / "algorithm_engineer.json",
    ROOT / "config" / "digital_employees" / "finance_risk_officer.json",
)


def provision_team(
    *,
    role_paths: Iterable[Path],
    username: Optional[str] = None,
    user_id: Optional[str] = None,
    repository_root: Path,
    mcp_timeout: float = 120.0,
    skip_mcp: bool = True,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Provision all requested roles and return one reviewable team report."""
    roles: List[Dict[str, Any]] = []
    failures: List[Dict[str, Any]] = []
    for role_path in role_paths:
        path = Path(role_path).resolve()
        try:
            report = provision(
                role_path=path,
                username=username,
                user_id=user_id,
                repository_root=repository_root,
                mcp_timeout=mcp_timeout,
                skip_mcp=skip_mcp,
                dry_run=dry_run,
            )
            roles.append({"role_config": str(path), **report})
        except Exception as exc:  # noqa: BLE001 - keep auditing the remaining roles
            failures.append(
                {
                    "role_config": str(path),
                    "status": "failed",
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                }
            )

    if failures and roles:
        status = "partial"
    elif failures:
        status = "failed"
    elif dry_run:
        status = "dry_run"
    else:
        status = "ready"
    return {
        "status": status,
        "team_size": len(roles) + len(failures),
        "provisioned": len(roles),
        "failed": len(failures),
        "mcp_enabled": not skip_mcp,
        "dry_run": dry_run,
        "roles": roles,
        "failures": failures,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="幂等部署最小数字员工团队")
    parser.add_argument(
        "role_configs",
        nargs="*",
        help="岗位 JSON；省略时部署产品经理、算法工程师和财务风险官",
    )
    parser.add_argument("--username")
    parser.add_argument("--user-id")
    parser.add_argument("--repository-root", default=str(ROOT))
    parser.add_argument("--mcp-timeout", type=float, default=120.0)
    parser.add_argument(
        "--with-mcp",
        action="store_true",
        help="同时发现并部署岗位声明的 MCP；默认只部署职责问答能力",
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    role_paths = [Path(item) for item in args.role_configs] or list(DEFAULT_ROLE_CONFIGS)
    report = provision_team(
        role_paths=role_paths,
        username=args.username,
        user_id=args.user_id,
        repository_root=Path(args.repository_root).resolve(),
        mcp_timeout=args.mcp_timeout,
        skip_mcp=not args.with_mcp,
        dry_run=args.dry_run,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] in {"ready", "dry_run"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
