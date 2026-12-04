"""Database-backed ingest job state with leases and retry/dead-letter.

The JSON store remains the zero-dependency local default. Production deployments
can set ``INGEST_JOB_BACKEND=database`` so API replicas and workers read the same
rows. PostgreSQL claims use ``FOR UPDATE SKIP LOCKED``; SQLite is supported for
single-node tests and development.
"""
from __future__ import annotations

import json
import hashlib
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import func, text
from sqlalchemy.orm import Session

from src.db.database import SessionLocal, engine
from src.db.models import Base, IngestJob, IngestWorkerLease
from src.utils import get_logger

logger = get_logger("ingest_job_store")

TERMINAL_STATUSES = frozenset({"done", "failed", "interrupted", "dead_letter"})
PENDING_STATUSES = frozenset({"queued", "running", "retrying"})


def _utcnow() -> datetime:
    return datetime.utcnow()


def _json_dump(value: Any) -> Optional[str]:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, default=str)


def _json_load(value: Optional[str], default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _timestamp(row_value: Optional[datetime]) -> Optional[float]:
    """Treat database datetimes as UTC even on Windows local-time hosts."""
    if row_value is None:
        return None
    if row_value.tzinfo is None:
        row_value = row_value.replace(tzinfo=timezone.utc)
    return row_value.timestamp()


@contextmanager
def _write_session():
    """Open a write transaction; SQLite reserves the writer before SELECTs.

    ``FOR UPDATE SKIP LOCKED`` is a no-op in SQLite. Without an immediate write
    transaction, two workers can select the same queued row before either one
    updates it. PostgreSQL keeps its normal transaction because row-level locks
    provide the same guarantee there.
    """
    with SessionLocal() as db:
        if db.get_bind().dialect.name == "sqlite":
            db.execute(text("BEGIN IMMEDIATE"))
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise


def _advisory_key(scope: str) -> int:
    raw = hashlib.sha256(scope.encode("utf-8")).digest()[:8]
    return int.from_bytes(raw, "big", signed=True)


def _lock_ingest_quota(db: Session, tenant_id: Optional[str]) -> None:
    """Serialize quota check + insert on PostgreSQL.

    A plain COUNT followed by INSERT lets concurrent requests both observe the
    same pre-limit count. Transaction advisory locks make the check and insert
    one logical operation without adding a tenant table.
    """
    if db.get_bind().dialect.name != "postgresql":
        return
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _advisory_key("ingest:global")})
    if tenant_id:
        db.execute(
            text("SELECT pg_advisory_xact_lock(:key)"),
            {"key": _advisory_key(f"ingest:tenant:{tenant_id}")},
        )


def _snapshot(row: IngestJob, *, include_checkpoint: bool = False) -> Dict[str, Any]:
    meta = _json_load(row.meta_json, {})
    result = _json_load(row.result_json, None)
    snapshot = {
        "job_id": row.job_id,
        "kind": row.kind,
        "label": row.label or "",
        "meta": meta if isinstance(meta, dict) else {},
        "owner": row.owner,
        "status": row.status,
        "progress": max(0.0, min(1.0, float(row.progress or 0) / 10000.0)),
        "stage": row.stage or "",
        "result": result,
        "error": row.error,
        "retry_count": int(row.retry_count or 0),
        "max_retries": int(row.max_retries or 0),
        "available_at": _timestamp(row.available_at),
        "created_at": _timestamp(row.created_at) or 0.0,
        "updated_at": _timestamp(row.updated_at) or 0.0,
    }
    if include_checkpoint:
        checkpoint = _json_load(row.checkpoint_json, None)
        snapshot["checkpoint"] = checkpoint if isinstance(checkpoint, dict) else None
    return snapshot


def _apply_fields(row: IngestJob, fields: Dict[str, Any]) -> None:
    for key, value in fields.items():
        if key == "meta":
            row.meta_json = _json_dump(value or {})
        elif key == "result":
            row.result_json = _json_dump(value)
        elif key == "checkpoint":
            row.checkpoint_json = _json_dump(value)
        elif key == "progress":
            row.progress = int(max(0.0, min(1.0, float(value or 0.0))) * 10000)
        elif key == "created_at" or key == "updated_at":
            if isinstance(value, datetime):
                setattr(row, key, value)
            elif value is not None:
                setattr(row, key, datetime.utcfromtimestamp(float(value)))
        elif key == "available_at":
            if isinstance(value, datetime):
                row.available_at = value
            elif value is not None:
                row.available_at = datetime.utcfromtimestamp(float(value))
        elif hasattr(row, key):
            setattr(row, key, value)


class DatabaseJobStore:
    """Shared task table backed by the application's SQL database."""

    def __init__(
        self,
        max_pending: int,
        max_pending_per_tenant: int,
        stale_seconds: int,
        retry_backoff_seconds: float = 0.0,
    ) -> None:
        self.max_pending = max(1, int(max_pending))
        self.max_pending_per_tenant = max(1, int(max_pending_per_tenant))
        self.stale_seconds = max(60, int(stale_seconds))
        self.retry_backoff_seconds = max(0.0, float(retry_backoff_seconds))
        self._initialized = False

    def _ensure_schema(self) -> None:
        if self._initialized:
            return
        # The API calls init_db() at startup. The worker can start first in a
        # fresh environment, so create only these two additive tables here.
        Base.metadata.create_all(
            bind=engine,
            tables=[IngestJob.__table__, IngestWorkerLease.__table__],
            checkfirst=True,
        )
        self._initialized = True

    def _pending_query(self, db: Session, tenant_id: Optional[str] = None):
        query = db.query(func.count(IngestJob.job_id)).filter(
            IngestJob.status.in_(PENDING_STATUSES)
        )
        if tenant_id is not None:
            query = query.filter(IngestJob.tenant_id == tenant_id)
        return query

    def _recover_stale(
        self,
        db: Session,
        retry_backoff_seconds: Optional[float] = None,
    ) -> None:
        """Requeue abandoned work, then dead-letter work that exhausted attempts."""
        backoff = (
            self.retry_backoff_seconds
            if retry_backoff_seconds is None
            else max(0.0, float(retry_backoff_seconds))
        )
        cutoff = _utcnow() - timedelta(seconds=self.stale_seconds)
        rows = (
            db.query(IngestJob)
            .filter(
                IngestJob.status == "running",
                IngestJob.updated_at < cutoff,
            )
            .order_by(IngestJob.updated_at.asc())
            .limit(100)
            .with_for_update(skip_locked=True)
            .all()
        )
        if not rows:
            return
        now = _utcnow()
        for row in rows:
            retry_count = int(row.retry_count or 0)
            row.error = f"任务超过 {self.stale_seconds} 秒无进度更新，执行进程可能已退出"
            row.updated_at = now
            row.owner = None
            if retry_count < int(row.max_retries or 0):
                row.retry_count = retry_count + 1
                row.status = "queued"
                row.stage = "retrying"
                row.available_at = now + timedelta(seconds=backoff)
            else:
                row.status = "dead_letter"
                row.stage = "dead_letter"
                row.available_at = now

    def create_job(
        self,
        job: Dict[str, Any],
        *,
        tenant_id: Optional[str],
    ) -> None:
        self._ensure_schema()
        with _write_session() as db:
            _lock_ingest_quota(db, tenant_id)
            self._recover_stale(db)
            if self._pending_query(db).scalar() >= self.max_pending:
                raise RuntimeError("ingest_queue_full")
            if tenant_id and self._pending_query(db, tenant_id).scalar() >= self.max_pending_per_tenant:
                raise RuntimeError("ingest_tenant_queue_full")
            now = _utcnow()
            row = IngestJob(
                job_id=str(job["job_id"]),
                kind=str(job.get("kind") or ""),
                label=str(job.get("label") or "")[:512],
                status="queued",
                stage="queued",
                progress=0,
                owner=job.get("owner"),
                tenant_id=tenant_id,
                meta_json=_json_dump(job.get("meta") or {}),
                result_json=None,
                error=None,
                retry_count=0,
                max_retries=int(job.get("max_retries", 2) or 0),
                available_at=now,
                created_at=datetime.utcfromtimestamp(
                    float(job.get("created_at") or _timestamp(now))
                ),
                updated_at=datetime.utcfromtimestamp(
                    float(job.get("updated_at") or _timestamp(now))
                ),
            )
            db.add(row)

    def claim_next(self, worker_id: str, retry_backoff_seconds: float) -> Optional[Dict[str, Any]]:
        self._ensure_schema()
        with _write_session() as db:
            self._recover_stale(db, retry_backoff_seconds=retry_backoff_seconds)
            now = _utcnow()
            row = (
                db.query(IngestJob)
                .filter(
                    IngestJob.status == "queued",
                    IngestJob.available_at <= now,
                )
                .order_by(IngestJob.created_at.asc(), IngestJob.job_id.asc())
                .with_for_update(skip_locked=True)
                .first()
            )
            if row is None:
                return None
            row.status = "running"
            row.stage = "claimed"
            row.owner = str(worker_id)
            row.progress = max(1, int(row.progress or 0))
            row.updated_at = now
            snapshot = _snapshot(row, include_checkpoint=True)
            return snapshot

    def get_job(self, job_id: str, *, include_checkpoint: bool = False) -> Optional[Dict[str, Any]]:
        self._ensure_schema()
        with SessionLocal() as db:
            row = db.get(IngestJob, job_id)
            return _snapshot(row, include_checkpoint=include_checkpoint) if row is not None else None

    def update_job(
        self,
        job_id: str,
        *,
        expected_owner: Optional[str] = None,
        **fields: Any,
    ) -> bool:
        self._ensure_schema()
        with _write_session() as db:
            query = db.query(IngestJob).filter(IngestJob.job_id == job_id)
            if expected_owner is not None:
                query = query.filter(
                    IngestJob.owner == str(expected_owner),
                    IngestJob.status == "running",
                )
            row = query.with_for_update().first()
            if row is None:
                return False
            _apply_fields(row, fields)
            row.updated_at = _utcnow()
            return True

    def touch_job(self, job_id: str, owner: str) -> bool:
        """Renew a running task's lease without changing its progress."""
        self._ensure_schema()
        with _write_session() as db:
            row = (
                db.query(IngestJob)
                .filter(
                    IngestJob.job_id == job_id,
                    IngestJob.status == "running",
                    IngestJob.owner == owner,
                )
                .with_for_update()
                .first()
            )
            if row is None:
                return False
            row.updated_at = _utcnow()
            return True

    def fail_job(
        self,
        job_id: str,
        error: str,
        *,
        retryable: bool,
        retry_backoff_seconds: float,
        expected_owner: Optional[str] = None,
    ) -> Dict[str, Any]:
        self._ensure_schema()
        with _write_session() as db:
            query = db.query(IngestJob).filter(IngestJob.job_id == job_id)
            if expected_owner is not None:
                query = query.filter(
                    IngestJob.owner == str(expected_owner),
                    IngestJob.status == "running",
                )
            row = query.with_for_update().first()
            if row is None:
                return {
                    "status": "missing" if expected_owner is None else "lease_lost",
                    "retry_count": 0,
                }
            now = _utcnow()
            retry_count = int(row.retry_count or 0)
            can_retry = retryable and retry_count < int(row.max_retries or 0)
            if can_retry:
                row.retry_count = retry_count + 1
                row.status = "queued"
                row.stage = "retrying"
                row.available_at = now + timedelta(seconds=max(0.0, retry_backoff_seconds))
            else:
                row.status = "dead_letter" if retryable else "failed"
                row.stage = "dead_letter" if retryable else "failed"
                row.available_at = now
            row.error = str(error)[:2000]
            row.owner = None
            row.updated_at = now
            snapshot = _snapshot(row)
            return snapshot

    def list_jobs(
        self,
        *,
        limit: int,
        status: Optional[str],
        user_id: Optional[str],
    ) -> List[Dict[str, Any]]:
        self._ensure_schema()
        with SessionLocal() as db:
            query = db.query(IngestJob)
            if status:
                query = query.filter(IngestJob.status == status)
            if user_id is not None:
                # JSON-backed tasks historically used meta.user_id. Keep that
                # representation when serializing, while indexing tenant_id.
                query = query.filter(IngestJob.tenant_id == user_id)
            rows = (
                query.order_by(IngestJob.created_at.desc(), IngestJob.job_id.desc())
                .limit(max(1, min(int(limit), 200)))
                .all()
            )
            return [_snapshot(row) for row in rows]

    def stats(self, user_id: Optional[str] = None) -> Dict[str, Any]:
        self._ensure_schema()
        with SessionLocal() as db:
            query = db.query(IngestJob.status, func.count(IngestJob.job_id))
            if user_id is not None:
                query = query.filter(IngestJob.tenant_id == user_id)
            statuses = {str(status): int(count) for status, count in query.group_by(IngestJob.status).all()}
            total = sum(statuses.values())
            pending = sum(count for status, count in statuses.items() if status in PENDING_STATUSES)
            return {"total": total, "pending": pending, "by_status": statuses}

    def write_worker_heartbeat(self, worker_id: str) -> None:
        self._ensure_schema()
        with _write_session() as db:
            row = db.get(IngestWorkerLease, worker_id)
            if row is None:
                row = IngestWorkerLease(worker_id=worker_id, updated_at=_utcnow())
                db.add(row)
            else:
                row.updated_at = _utcnow()

    def worker_health(self, max_age_seconds: float) -> Dict[str, Any]:
        self._ensure_schema()
        with SessionLocal() as db:
            row = db.query(IngestWorkerLease).order_by(IngestWorkerLease.updated_at.desc()).first()
            if row is None:
                return {"status": "missing"}
            age = max(0.0, (_utcnow() - row.updated_at).total_seconds())
            return {
                "status": "healthy" if age <= max(1.0, float(max_age_seconds)) else "stale",
                "age_seconds": round(age, 1),
            }


__all__ = ["DatabaseJobStore", "PENDING_STATUSES", "TERMINAL_STATUSES"]
