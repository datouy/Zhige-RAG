from __future__ import annotations

import json
import os
import subprocess
import sys
import time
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
    sql_jobs.remove_worker_heartbeat("worker-a")
    assert sql_jobs.worker_health(max_age_seconds=30)["status"] == "missing"


def test_interrupted_jobs_release_pending_original_blobs(monkeypatch, tmp_path):
    from src import ingest_jobs_sql as sql_jobs
    from src.db.models import Base, IngestJob, IngestWorkerHeartbeat, StoredDocumentBlob
    from src.raw_storage import store_pending_blob

    engine = create_engine(f"sqlite:///{tmp_path / 'blob-jobs.db'}")
    Base.metadata.create_all(
        engine,
        tables=[
            IngestJob.__table__,
            IngestWorkerHeartbeat.__table__,
            StoredDocumentBlob.__table__,
        ],
    )
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(sql_jobs, "SessionLocal", factory)

    def pending_blob(source: str) -> str:
        db = factory()
        try:
            with db.begin():
                return store_pending_blob(
                    db,
                    user_id="u1",
                    kb_id="kb1",
                    source=source,
                    original_name=source,
                    content=b"pending-content",
                )
        finally:
            db.close()

    stale_blob = pending_blob("stale.md")
    stale_job = sql_jobs.create_job(
        "file",
        "stale",
        {"blob_id": stale_blob},
        owner_id="api",
        max_jobs=10,
        max_pending=10,
        stale_seconds=60,
    )
    assert sql_jobs.claim_next_job("worker-a", stale_seconds=60)["job_id"] == stale_job
    with factory.begin() as session:
        session.query(IngestJob).filter(IngestJob.id == stale_job).update(
            {IngestJob.updated_at: 0.0}
        )
    trigger_job = sql_jobs.create_job(
        "file",
        "trigger-normalize",
        {},
        owner_id="api",
        max_jobs=10,
        max_pending=10,
        stale_seconds=60,
    )
    assert sql_jobs.get_job(stale_job)["status"] == "interrupted"
    check = factory()
    try:
        assert check.get(StoredDocumentBlob, stale_blob) is None
    finally:
        check.close()
    sql_jobs.claim_next_job("setup-worker", stale_seconds=60)
    sql_jobs.update_job(trigger_job, {"status": "done"})

    shutdown_blob = pending_blob("shutdown.md")
    shutdown_job = sql_jobs.create_job(
        "file",
        "shutdown",
        {"blob_id": shutdown_blob},
        owner_id="api",
        max_jobs=10,
        max_pending=10,
        stale_seconds=60,
    )
    claimed = sql_jobs.claim_next_job("worker-b", stale_seconds=60)
    assert claimed is not None and claimed["job_id"] == shutdown_job
    assert sql_jobs.interrupt_owner("worker-b", "服务关闭") == 1
    assert sql_jobs.get_job(shutdown_job)["status"] == "interrupted"
    verify = factory()
    try:
        assert verify.get(StoredDocumentBlob, shutdown_blob) is None
    finally:
        verify.close()


def test_expired_worker_heartbeat_interrupts_running_job_before_long_stale_window(
    monkeypatch, tmp_path
):
    from src import ingest_jobs_sql as sql_jobs
    from src.db.models import Base, IngestJob, IngestWorkerHeartbeat

    engine = create_engine(f"sqlite:///{tmp_path / 'lease-heartbeat.db'}")
    Base.metadata.create_all(
        engine,
        tables=[IngestJob.__table__, IngestWorkerHeartbeat.__table__],
    )
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(sql_jobs, "SessionLocal", factory)

    job_id = sql_jobs.create_job(
        "file",
        "长任务",
        {},
        owner_id="api",
        max_jobs=10,
        max_pending=10,
        stale_seconds=3600,
    )
    claimed = sql_jobs.claim_next_job("dead-worker", stale_seconds=3600)
    assert claimed is not None and claimed["job_id"] == job_id
    sql_jobs.write_worker_heartbeat("dead-worker")
    with factory.begin() as session:
        session.query(IngestWorkerHeartbeat).filter(
            IngestWorkerHeartbeat.worker_id == "dead-worker"
        ).update({IngestWorkerHeartbeat.updated_at: time.time() - 1000})

    trigger = sql_jobs.create_job(
        "file",
        "触发租约检查",
        {},
        owner_id="api",
        max_jobs=10,
        max_pending=10,
        stale_seconds=3600,
    )
    interrupted = sql_jobs.get_job(job_id)
    assert interrupted is not None
    assert interrupted["status"] == "interrupted"
    assert "心跳失联" in interrupted["error"]
    assert sql_jobs.get_job(trigger)["status"] == "queued"
    engine.dispose()


def test_normalize_only_releases_pending_blobs_from_interrupted_jobs(
    monkeypatch, tmp_path
):
    from src import ingest_jobs_sql as sql_jobs
    from src.db.models import Base, IngestJob, IngestWorkerHeartbeat, StoredDocumentBlob
    from src.raw_storage import store_pending_blob

    engine = create_engine(f"sqlite:///{tmp_path / 'normalize-targets.db'}")
    Base.metadata.create_all(
        engine,
        tables=[
            IngestJob.__table__,
            IngestWorkerHeartbeat.__table__,
            StoredDocumentBlob.__table__,
        ],
    )
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(sql_jobs, "SessionLocal", factory)

    def pending_blob(source: str) -> str:
        db = factory()
        try:
            with db.begin():
                return store_pending_blob(
                    db,
                    user_id="u1",
                    kb_id="kb1",
                    source=source,
                    original_name=source,
                    content=b"content",
                )
        finally:
            db.close()

    stale_blob = pending_blob("stale.md")
    stale_job = sql_jobs.create_job(
        "file",
        "stale",
        {"blob_id": stale_blob},
        owner_id="api",
        max_jobs=10,
        max_pending=10,
        stale_seconds=60,
    )
    assert sql_jobs.claim_next_job("dead-worker", stale_seconds=60)["job_id"] == stale_job

    fresh_blob = pending_blob("fresh.md")
    fresh_job = sql_jobs.create_job(
        "file",
        "fresh",
        {"blob_id": fresh_blob},
        owner_id="api",
        max_jobs=10,
        max_pending=10,
        stale_seconds=60,
    )
    claimed = sql_jobs.claim_next_job("live-worker", stale_seconds=60)
    assert claimed is not None and claimed["job_id"] == fresh_job
    sql_jobs.write_worker_heartbeat("live-worker")
    with factory.begin() as session:
        session.query(IngestJob).filter(IngestJob.id == stale_job).update(
            {IngestJob.updated_at: 0.0}
        )

    with factory.begin() as session:
        assert sql_jobs._normalize(session, 60) == 1

    assert sql_jobs.get_job(stale_job)["status"] == "interrupted"
    assert sql_jobs.get_job(fresh_job)["status"] == "running"
    check = factory()
    try:
        assert check.get(StoredDocumentBlob, stale_blob) is None
        assert check.get(StoredDocumentBlob, fresh_blob) is not None
    finally:
        check.close()

    assert sql_jobs.interrupt_owner("live-worker", "cleanup") == 1
    engine.dispose()
