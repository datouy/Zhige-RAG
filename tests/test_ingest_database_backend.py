from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src import ingest_jobs
from src.db.models import Base


def test_database_ingest_jobs_claim_once_and_share_worker_lease(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(ingest_jobs, "_db_session", factory)
    monkeypatch.setenv("INGEST_JOB_BACKEND", "database")
    monkeypatch.setenv("INGEST_EXECUTION_MODE", "worker")

    job_id = ingest_jobs.create_job("document", "制度文件", {"kb_id": "kb-1"})
    assert ingest_jobs.get_job(job_id)["status"] == "queued"
    first = ingest_jobs.claim_next_job("worker-a")
    assert first["job_id"] == job_id
    assert first["owner"] == "worker-a"
    assert ingest_jobs.claim_next_job("worker-b") is None

    assert ingest_jobs.update_job(
        job_id,
        status="done",
        stage="done",
        progress=1.0,
        result={"chunks": 9},
    )
    job = ingest_jobs.get_job(job_id)
    assert job["status"] == "done"
    assert job["result"] == {"chunks": 9}
    assert ingest_jobs.stats()["by_status"] == {"done": 1}

    ingest_jobs.write_worker_heartbeat("ingest-worker-a")
    health = ingest_jobs.worker_health(max_age_seconds=60)
    assert health["status"] == "healthy"
    assert health["state_backend"] == "database"


def test_database_backend_is_selected_by_environment(monkeypatch):
    monkeypatch.setenv("INGEST_JOB_BACKEND", "postgres")
    assert ingest_jobs._database_backend() is True
    monkeypatch.setenv("INGEST_JOB_BACKEND", "json")
    assert ingest_jobs._database_backend() is False
