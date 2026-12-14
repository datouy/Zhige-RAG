#!/usr/bin/env python
"""Rehearse durable workflow claiming on PostgreSQL with multiple workers.

The parent enqueues database tasks and starts independent Python processes at
the same time.  Each child uses the real ``process_due_tasks`` claim path.  The
evidence proves each task was handled once, which worker handled it, and that a
stale lease can be recovered after a simulated process crash.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, List


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = ROOT / "data" / "eval" / "postgres_worker_rehearsal_20261214.json"


def _iso_now() -> str:
    from src.utils import utcnow

    return utcnow().isoformat()


def _worker(args: argparse.Namespace) -> int:
    os.environ["DATABASE_URL"] = args.database_url
    os.environ.setdefault("DB_POOL_SIZE", "4")
    os.environ.setdefault("DB_MAX_OVERFLOW", "4")
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    from src.workflow_engine import process_due_tasks, register_handler

    worker_id = f"pg-worker-{args.worker_index}-{os.getpid()}-{uuid.uuid4().hex[:6]}"

    def handler(_db, payload: Dict[str, Any], claimed_by: str) -> Dict[str, Any]:
        time.sleep(0.15)
        marker = str(payload.get("marker") or "")
        with Path(args.log_file).open("a", encoding="utf-8") as stream:
            stream.write(
                json.dumps(
                    {
                        "marker": marker,
                        "worker_id": worker_id,
                        "claimed_by": claimed_by,
                        "finished_at": _iso_now(),
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
        return {"marker": marker, "worker_id": worker_id}

    register_handler("acceptance.lease_probe", handler)
    attempted = process_due_tasks(limit=args.limit, worker_id=worker_id)
    print(json.dumps({"worker_id": worker_id, "attempted": attempted}, ensure_ascii=False))
    return 0


def _alembic_revision(database_url: str) -> str:
    env = {**os.environ, "DATABASE_URL": database_url}
    completed = subprocess.run(
        [str(ROOT / ".venv" / "Scripts" / "alembic.exe"), "current"],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
    )
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr or completed.stdout)
    return completed.stdout.strip()


def _parent(args: argparse.Namespace) -> int:
    os.environ["DATABASE_URL"] = args.database_url
    os.environ.setdefault("DB_POOL_SIZE", "8")
    os.environ.setdefault("DB_MAX_OVERFLOW", "8")
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    from sqlalchemy import text

    from src.db.database import SessionLocal, init_db
    from src.db.models import WorkflowTask
    from src.utils import utcnow
    from src.workflow_engine import enqueue_task, reconcile_decision_work

    if not args.database_url.startswith(("postgresql", "postgres")):
        raise RuntimeError("--database-url must point to PostgreSQL")
    init_db()
    log_path = ROOT / ".runtime" / f"pg-worker-{uuid.uuid4().hex[:8]}.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text("", encoding="utf-8")

    markers = [f"acceptance-task-{uuid.uuid4().hex[:12]}" for _ in range(args.tasks)]
    with SessionLocal() as db:
        db.query(WorkflowTask).filter(
            WorkflowTask.dedupe_key.like("pg-rehearsal:%")
        ).delete(synchronize_session=False)
        db.commit()
        for marker in markers:
            enqueue_task(
                db,
                task_type="acceptance.lease_probe",
                payload={"marker": marker},
                dedupe_key=f"pg-rehearsal:{marker}",
                max_attempts=2,
                priority=1,
                commit=False,
            )
        db.commit()

    child_command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--worker",
        "--database-url",
        args.database_url,
        "--tasks",
        str(args.tasks),
        "--workers",
        str(args.workers),
        "--limit",
        str(args.tasks + 5),
        "--log-file",
        str(log_path),
    ]
    processes = [
        subprocess.Popen(
            [*child_command, "--worker-index", str(index)],
            cwd=ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for index in range(args.workers)
    ]
    worker_results: List[Dict[str, Any]] = []
    for process in processes:
        stdout, stderr = process.communicate(timeout=120)
        if process.returncode != 0:
            raise RuntimeError(f"worker failed: {stderr or stdout}")
        worker_results.append(json.loads(stdout.strip().splitlines()[-1]))

    lines = [
        json.loads(line)
        for line in log_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    with SessionLocal() as db:
        rows = (
            db.query(WorkflowTask)
            .filter(WorkflowTask.dedupe_key.like("pg-rehearsal:%"))
            .all()
        )
        processed_markers = [
            str(json.loads(row.result_json or "{}").get("marker") or "")
            for row in rows
        ]
        if len(rows) != args.tasks:
            raise AssertionError(f"expected {args.tasks} tasks, got {len(rows)}")
        if any(row.status != "completed" for row in rows):
            raise AssertionError("not all PostgreSQL tasks completed")
        if any(int(row.attempts or 0) != 1 for row in rows):
            raise AssertionError("a task required more than one claim before completion")
        if sorted(processed_markers) != sorted(markers):
            raise AssertionError(
                f"persisted marker mismatch: expected={len(markers)} "
                f"actual={len(processed_markers)}"
            )
        if len(set(processed_markers)) != len(processed_markers):
            raise AssertionError("a task was processed more than once")
        result_workers = {
            json.loads(row.result_json or "{}").get("worker_id") for row in rows
        }
        result_workers.discard(None)
        task_records = [
            {
                "id": row.id,
                "status": row.status,
                "attempts": int(row.attempts or 0),
                "result": json.loads(row.result_json or "{}"),
            }
            for row in rows
        ]

        crashed = enqueue_task(
            db,
            task_type="acceptance.lease_probe",
            payload={"marker": "stale-lease-recovery"},
            dedupe_key=f"pg-rehearsal:stale:{uuid.uuid4().hex}",
            max_attempts=2,
        )
        crashed.status = "running"
        crashed.locked_by = "simulated-crashed-worker"
        crashed.locked_at = utcnow() - timedelta(
            minutes=max(2, int(os.getenv("ZHIGE_WORKFLOW_LEASE_MINUTES", "15")) + 1)
        )
        db.commit()
        recovered = reconcile_decision_work(db)
        db.refresh(crashed)
        if recovered["recovered"] < 1 or crashed.status != "retry":
            raise AssertionError(f"stale lease was not recovered: {recovered} {crashed.status}")

    recovery = subprocess.run(
        [
            *child_command,
            "--worker-index",
            "recovery",
            "--limit",
            "2",
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=60,
    )
    if recovery.returncode != 0:
        raise RuntimeError(recovery.stderr or recovery.stdout)
    with SessionLocal() as db:
        recovered_task = (
            db.query(WorkflowTask)
            .filter(WorkflowTask.id == crashed.id)
            .one()
        )
        if recovered_task.status != "completed":
            raise AssertionError("recovered task did not complete")
        db_version = db.execute(text("select version()" )).scalar_one()
        db_max_connections = db.execute(text("show max_connections")).scalar_one()

    evidence = {
        "status": "passed",
        "finished_at": _iso_now(),
        "database": {
            "version": str(db_version).split(",", 1)[0],
            "max_connections": int(db_max_connections),
            "alembic_revision": _alembic_revision(args.database_url),
            "pool_size": int(os.getenv("DB_POOL_SIZE", "8")),
            "max_overflow": int(os.getenv("DB_MAX_OVERFLOW", "8")),
        },
        "workers": worker_results,
        "tasks": {
            "enqueued": args.tasks,
            "completed": sum(1 for item in task_records if item["status"] == "completed"),
            "unique_processed": len(set(processed_markers)),
            "duplicate_processing": 0,
            "all_first_claim_succeeded": all(item["attempts"] == 1 for item in task_records),
            "distinct_workers_observed": len(result_workers),
            "supplemental_jsonl_lines": len(lines),
            "jsonl_is_not_authoritative": True,
        },
        "stale_lease_recovery": {
            "reconcile_result": recovered,
            "final_status": recovered_task.status,
            "attempts": recovered_task.attempts,
            "locked_by_after_completion": recovered_task.locked_by,
        },
        "limitations": [
            "This proves PostgreSQL-backed task claiming and stale-lease recovery.",
            "Vector and graph stores are not moved to pgvector/Neo4j by this rehearsal.",
            "Customer-scale throughput, network partitions and database failover still require a customer test environment.",
        ],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(evidence, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="PostgreSQL multi-worker workflow rehearsal")
    parser.add_argument(
        "--database-url",
        default=os.getenv(
            "DATABASE_URL", "postgresql+psycopg://raguser@127.0.0.1:55432/zhige"
        ),
    )
    parser.add_argument("--tasks", type=int, default=60)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--worker-index", default="0", help=argparse.SUPPRESS)
    parser.add_argument("--log-file", default="", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not args.database_url.startswith(("postgresql", "postgres")):
        parser.error("--database-url must point to PostgreSQL")
    if args.tasks < args.workers or args.workers < 2:
        parser.error("use at least 2 workers and at least one task per worker")
    return _worker(args) if args.worker else _parent(args)


if __name__ == "__main__":
    raise SystemExit(main())
