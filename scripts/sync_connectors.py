#!/usr/bin/env python
"""Run incremental source connectors from a scheduler or terminal."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from api.deps import get_cached_config
from src.connectors.service import sync_connector_by_id
from src.db.database import SessionLocal, init_db
from src.db.models import SourceConnector


def main() -> int:
    parser = argparse.ArgumentParser(description="增量同步外部数据源")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--id", action="append", help="连接器 ID，可重复传入")
    group.add_argument("--all", action="store_true", help="同步全部已启用连接器")
    parser.add_argument("--force", action="store_true", help="忽略游标，全量重新扫描")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    args = parser.parse_args()

    init_db()
    cfg = get_cached_config(str(ROOT / "config" / "config.yaml"))
    db = SessionLocal()
    try:
        query = db.query(SourceConnector)
        if args.id:
            rows = query.filter(SourceConnector.id.in_(args.id)).all()
        else:
            rows = query.filter(SourceConnector.enabled.is_(True)).all()
        connector_ids = [row.id for row in rows]
    finally:
        db.close()

    results = []
    failures = 0
    for connector_id in connector_ids:
        try:
            summary = sync_connector_by_id(connector_id, cfg, force=args.force)
            results.append({"id": connector_id, "status": "ok", **summary})
        except Exception as exc:  # noqa: BLE001
            failures += 1
            results.append({"id": connector_id, "status": "failed", "error": str(exc)})
    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        for item in results:
            print(f"{item['id']}: {item['status']} {item}")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
