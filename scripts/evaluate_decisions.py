"""Evaluate business decision outcomes and digital-employee operations."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.agent_runs import agent_run_metrics
from src.db.database import SessionLocal, init_db
from src.decision_cases import decision_quality_metrics
from src.db.models import DecisionCase


def evaluate(*, min_success_rate: float = 0.0, min_adoption_rate: float = 0.0) -> dict:
    init_db()
    db = SessionLocal()
    try:
        rows = db.query(DecisionCase).all()
        decision = decision_quality_metrics(rows)
        agents = agent_run_metrics(db, days=30)
    finally:
        db.close()
    failures = []
    success = decision.get("outcome_success_rate")
    adoption = decision.get("recommendation_adoption_rate")
    if success is not None and success < min_success_rate:
        failures.append(f"outcome_success_rate {success:.4f} < {min_success_rate:.4f}")
    if adoption is not None and adoption < min_adoption_rate:
        failures.append(f"recommendation_adoption_rate {adoption:.4f} < {min_adoption_rate:.4f}")
    return {
        "status": "failed" if failures else "ok",
        "decision_metrics": decision,
        "agent_metrics_30d": agents,
        "failures": failures,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="评估决策质量与数字员工运营指标")
    parser.add_argument("--output", default="data/eval/decision_metrics_latest.json")
    parser.add_argument("--min-success-rate", type=float, default=0.0)
    parser.add_argument("--min-adoption-rate", type=float, default=0.0)
    args = parser.parse_args()
    report = evaluate(
        min_success_rate=args.min_success_rate,
        min_adoption_rate=args.min_adoption_rate,
    )
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
