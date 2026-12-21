from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


ROOT = Path(__file__).resolve().parent.parent


def _env(tmp_path: Path) -> dict[str, str]:
    return {
        **os.environ,
        "DB_PATH": str(tmp_path / "jobs.db"),
        "RAG_DATA_DIR": str(tmp_path),
        "INGEST_JOB_BACKEND": "sql",
        "INGEST_EXECUTION_MODE": "worker",
        "PYTHONUTF8": "1",
    }


def _python(script: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        timeout=45,
        check=True,
    )


def test_sql_job_store_claims_once_and_persists_progress(tmp_path):
    env = _env(tmp_path)
    setup = _python(
        """
import json
from src.db.database import init_db
import src.ingest_jobs as jobs
init_db()
job_id = jobs.create_job('file', '并发任务.pdf', {'tenant': 't1', 'kb_id': 'kb-1'})
print(json.dumps({'job_id': job_id}, ensure_ascii=False))
""",
        env,
    )
    job_id = json.loads(setup.stdout.strip().splitlines()[-1])["job_id"]

    claim_script = """
import json
import sys
import src.ingest_jobs as jobs
claimed = jobs.claim_next_job(sys.argv[1])
print(json.dumps(claimed, ensure_ascii=False))
"""
    workers = [
        subprocess.Popen(
            [sys.executable, "-c", claim_script, f"sql-worker-{index}"],
            cwd=ROOT,
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        for index in range(2)
    ]
    claims = []
    for worker in workers:
        stdout, stderr = worker.communicate(timeout=45)
        assert worker.returncode == 0, stderr
        claims.append(json.loads(stdout.strip().splitlines()[-1]))

    winners = [claim for claim in claims if claim is not None]
    assert len(winners) == 1
    winner = winners[0]
    assert winner["job_id"] == job_id
    assert winner["status"] == "running"
    assert winner["meta"] == {"tenant": "t1", "kb_id": "kb-1"}

    inspect_script = f"""
import json
import src.ingest_jobs as jobs
assert jobs.update_job({job_id!r}, status='done', stage='done', progress=1.0,
                       result={{'inserted': 3}}, error=None)
jobs.write_worker_heartbeat('sql-worker-final')
print(json.dumps({{
    'job': jobs.get_job({job_id!r}),
    'list': jobs.list_jobs(limit=10, status='done'),
    'stats': jobs.stats(),
    'heartbeat': jobs.worker_health(max_age_seconds=30),
}}, ensure_ascii=False))
"""
    observed = json.loads(
        _python(inspect_script, env).stdout.strip().splitlines()[-1]
    )

    assert observed["job"]["status"] == "done"
    assert observed["job"]["result"] == {"inserted": 3}
    assert observed["list"][0]["job_id"] == job_id
    assert observed["stats"] == {
        "total": 1,
        "pending": 0,
        "by_status": {"done": 1},
    }
    assert observed["heartbeat"]["status"] == "healthy"
    assert observed["heartbeat"]["backend"] == "sql"
    assert observed["heartbeat"]["active_workers"] == 1


def test_sql_store_bounds_recovery_and_lease_health(monkeypatch, tmp_path):
    from src import ingest_jobs_sql as sql_jobs
    from src.db.models import Base, IngestJob, IngestWorkerHeartbeat

    engine = create_engine(f"sqlite:///{tmp_path / 'direct-jobs.db'}")
    Base.metadata.create_all(
        engine,
        tables=[IngestJob.__table__, IngestWorkerHeartbeat.__table__],
    )
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(sql_jobs, "SessionLocal", factory)

    def create(label: str, *, max_jobs: int = 10, max_pending: int = 10) -> str:
        return sql_jobs.create_job(
            "file",
            label,
            {"tenant": "测试"},
            owner_id="api-owner",
            max_jobs=max_jobs,
            max_pending=max_pending,
            stale_seconds=60,
        )

    first = create("one", max_pending=1)
    with pytest.raises(sql_jobs.QueueFullError, match="入库队列已满"):
        create("blocked", max_pending=1)
    claimed = sql_jobs.claim_next_job("worker-a", stale_seconds=60)
    assert claimed is not None and claimed["job_id"] == first
    assert sql_jobs.update_job(first, {"status": "done", "progress": 2.0}) is True
    assert sql_jobs.update_job(first, {}) is True
    assert sql_jobs.update_job("missing", {}) is False

    second = create("two", max_jobs=2)
    third = create("three", max_jobs=2, max_pending=2)
    assert sql_jobs.get_job(first) is None
    assert {item["job_id"] for item in sql_jobs.list_jobs(1)} == {third}

    assert sql_jobs.claim_next_job("worker-b", stale_seconds=60)["job_id"] == second
    assert sql_jobs.interrupt_owner("worker-b", "服务关闭") == 1
    assert sql_jobs.get_job(second)["status"] == "interrupted"

    # A queued job with an expired lease is normalized before the queue limit
    # is evaluated, so it cannot occupy capacity forever.
    with factory.begin() as session:
        session.query(IngestJob).filter(IngestJob.id == third).update(
            {IngestJob.updated_at: 0.0}
        )
    fourth = create("four", max_pending=1)
    assert sql_jobs.get_job(third)["status"] == "interrupted"
    assert sql_jobs.stats()["by_status"]["interrupted"] == 2

    sql_jobs.write_worker_heartbeat("worker-a")
    sql_jobs.write_worker_heartbeat("worker-a")
    with factory.begin() as session:
        session.query(IngestWorkerHeartbeat).filter(
            IngestWorkerHeartbeat.worker_id == "worker-a"
        ).update({IngestWorkerHeartbeat.updated_at: 0.0})
    stale = sql_jobs.worker_health(max_age_seconds=30)
    assert stale["status"] == "stale" and stale["active_workers"] == 0
    sql_jobs.write_worker_heartbeat("worker-a")
    assert sql_jobs.worker_health(max_age_seconds=30)["status"] == "healthy"
    assert sql_jobs.get_job(fourth)["status"] == "queued"
