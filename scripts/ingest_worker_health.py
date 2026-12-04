"""Container health probe for the isolated ingest worker."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.ingest_jobs import worker_health  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="检查入库 worker 心跳")
    parser.add_argument("--max-age", type=float, default=60.0)
    args = parser.parse_args()
    status = worker_health(max_age_seconds=max(1.0, args.max_age))
    print(json.dumps(status, ensure_ascii=False))
    return 0 if status.get("status") == "healthy" else 1


if __name__ == "__main__":
    raise SystemExit(main())
