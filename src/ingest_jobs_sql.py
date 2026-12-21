"""Relational storage for ingestion jobs and worker leases.

The public facade remains :mod:`src.ingest_jobs`; callers and historical JSON
files do not need to know which backend is active.  Every mutation is a short
database transaction.  Claiming a queued row uses ``UPDATE ... WHERE
status='queued'`` so two workers racing on the same candidate cannot both win.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.exc import OperationalError

from src.db.database import SessionLocal
from src.db.models import IngestJob, IngestWorkerHeartbeat

TERMINAL_STATUSES = frozenset({"done", "failed", "interrupted"})
_WORKER_LEASE_SECONDS = max(
    60,
    int(os.getenv("INGEST_WORKER_LEASE_SECONDS", "180") or 180),
)


class QueueFullError(RuntimeError):
    """Raised when relational job storage reaches its configured bounds."""


def _json_dump(value: Any, *, empty: Any = None) -> str:
    if value is None:
        value = empty
    return json.dumps(value, ensure_ascii=False, default=str)


def _json_load(value: Optional[str], default: Any) -> Any:
    if value is None or value == "":
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError, json.JSONDecodeError):
        return default


def _row_to_job(row: IngestJob) -> Dict[str, Any]:
    return {
        "job_id": row.id,
        "kind": row.kind,
        "label": row.label,
        "meta": _json_load(row.meta_json, {}),
        "owner": row.owner,
        "status": row.status,
        "progress": float(row.progress or 0.0),
        "stage": row.stage,
        "result": _json_load(row.result_json, None),
        "error": row.error,
        "created_at": float(row.created_at),
        "updated_at": float(row.updated_at),
    }


def _blob_ids_from_rows(rows: Iterable[IngestJob]) -> List[str]:
    blob_ids: List[str] = []
    for row in rows:
        meta = _json_load(row.meta_json, {})
        if not isinstance(meta, dict):
            continue
        blob_id = str(meta.get("blob_id") or "").strip()
        if blob_id:
            blob_ids.append(blob_id)
    return sorted(set(blob_ids))


def _discard_pending_blobs(session: Any, blob_ids: Iterable[str]) -> None:
    """Reclaim uploads whose jobs were interrupted before activation.

    Runs inside a SAVEPOINT so a cleanup failure cannot abort the job-state
    transaction on PostgreSQL. ``discard_pending_blob`` only removes rows that
    are still ``pending``; active/superseded originals are untouched.
    """
    ids = [value for value in blob_ids if value]
    if not ids:
        return
    try:
        from src.raw_storage import discard_pending_blob

        with session.begin_nested():
            for blob_id in ids:
                discard_pending_blob(blob_id, db=session)
    except Exception:  # noqa: BLE001 - state transition must still commit
        pass


def _normalize(session: Any, stale_seconds: int) -> int:
    now = time.time()
    cutoff = now - max(60, int(stale_seconds))
    stale_conditions = [IngestJob.updated_at < cutoff]
    stale_conditions.append(
        and_(
            IngestJob.status == "running",
            IngestJob.owner.in_(
                select(IngestWorkerHeartbeat.worker_id).where(
                    IngestWorkerHeartbeat.updated_at < now - _WORKER_LEASE_SECONDS
                )
            ),
        )
    )
    # Lock only the rows this transaction actually interrupts.  A worker may
    # renew its heartbeat between a plain SELECT and UPDATE; cleaning blobs
    # from the earlier snapshot would delete the original file of a job that
    # is still running.  SKIP LOCKED also lets concurrent normalizers make
    # progress without waiting on the same expired rows.
    stale_rows = (
        session.query(IngestJob)
        .filter(
            ~IngestJob.status.in_(TERMINAL_STATUSES),
            or_(*stale_conditions),
        )
        .order_by(IngestJob.created_at.asc(), IngestJob.id.asc())
        .with_for_update(skip_locked=True)
        .all()
    )
    if not stale_rows:
        return 0
    blob_ids = _blob_ids_from_rows(stale_rows)
    error = (
        "任务所属 worker 心跳失联，或超过租约时限无进度更新；"
        "执行进程可能已退出"
    )
    for row in stale_rows:
        row.status = "interrupted"
        row.stage = "interrupted"
        row.error = error
        row.updated_at = now
    session.flush()
    _discard_pending_blobs(session, blob_ids)
    return len(stale_rows)


def create_job(
    kind: str,
    label: str,
    meta: Optional[Dict[str, Any]],
    *,
    owner_id: str,
    max_jobs: int,
    max_pending: int,
    stale_seconds: int,
    session: Any = None,
) -> str:
    job_id = uuid.uuid4().hex[:12]
    now = time.time()
    if session is not None:
        _insert_job_row(
            session,
            job_id=job_id,
            kind=kind,
            label=label,
            meta=meta,
            owner_id=owner_id,
            max_jobs=max_jobs,
            max_pending=max_pending,
            stale_seconds=stale_seconds,
            now=now,
        )
        return job_id
    session = SessionLocal()
    try:
        with session.begin():
            _insert_job_row(
                session,
                job_id=job_id,
                kind=kind,
                label=label,
                meta=meta,
                owner_id=owner_id,
                max_jobs=max_jobs,
                max_pending=max_pending,
                stale_seconds=stale_seconds,
                now=now,
            )
        return job_id
    finally:
        session.close()


def _insert_job_row(
    session: Any,
    *,
    job_id: str,
    kind: str,
    label: str,
    meta: Optional[Dict[str, Any]],
    owner_id: str,
    max_jobs: int,
    max_pending: int,
    stale_seconds: int,
    now: float,
) -> None:
    _normalize(session, stale_seconds)
    pending = session.query(func.count(IngestJob.id)).filter(
        ~IngestJob.status.in_(TERMINAL_STATUSES)
    ).scalar()
    if int(pending or 0) >= int(max_pending):
        raise QueueFullError(
            f"入库队列已满（{int(pending or 0)}/{int(max_pending)}），请稍后再试"
        )

    total = int(session.query(func.count(IngestJob.id)).scalar() or 0)
    if total >= max_jobs:
        remove_count = total - max_jobs + 1
        completed = (
            session.query(IngestJob)
            .filter(IngestJob.status.in_(TERMINAL_STATUSES))
            .order_by(IngestJob.updated_at.asc())
            .limit(remove_count)
            .all()
        )
        for row in completed:
            session.delete(row)
        session.flush()
        remaining = int(session.query(func.count(IngestJob.id)).scalar() or 0)
        if remaining >= max_jobs:
            raise QueueFullError("任务数已达上限，且无可淘汰的已完成任务")

    session.add(
        IngestJob(
            id=job_id,
            kind=str(kind)[:32],
            label=str(label)[:512],
            status="queued",
            stage="queued",
            progress=0.0,
            owner=owner_id,
            meta_json=_json_dump(meta or {}, empty={}),
            result_json=None,
            error=None,
            created_at=now,
            updated_at=now,
        )
    )
    session.flush()


def get_job(job_id: str) -> Optional[Dict[str, Any]]:
    session = SessionLocal()
    try:
        row = session.get(IngestJob, str(job_id))
        return _row_to_job(row) if row is not None else None
    finally:
        session.close()


def update_job(job_id: str, fields: Dict[str, Any]) -> bool:
    allowed_text = {"kind", "label", "status", "stage", "owner", "error"}
    values: Dict[Any, Any] = {}
    for key, value in fields.items():
        if key in allowed_text:
            values[getattr(IngestJob, key)] = (
                None if value is None and key in {"owner", "error"} else str(value)
            )
        elif key == "progress":
            values[IngestJob.progress] = max(0.0, min(1.0, float(value)))
        elif key == "meta":
            values[IngestJob.meta_json] = _json_dump(value, empty={})
        elif key == "result":
            values[IngestJob.result_json] = (
                None if value is None else _json_dump(value)
            )
    if not values:
        return get_job(job_id) is not None
    values[IngestJob.updated_at] = time.time()

    session = SessionLocal()
    try:
        with session.begin():
            changed = (
                session.query(IngestJob)
                .filter(IngestJob.id == str(job_id))
                .update(values, synchronize_session=False)
            )
        return bool(changed)
    finally:
        session.close()


def claim_next_job(
    worker_id: str,
    *,
    stale_seconds: int,
) -> Optional[Dict[str, Any]]:
    now = time.time()
    last_error: Optional[OperationalError] = None
    for attempt in range(5):
        session = SessionLocal()
        try:
            with session.begin():
                _normalize(session, stale_seconds)
                candidate_ids: Iterable[str] = [
                    row[0]
                    for row in (
                        session.query(IngestJob.id)
                        .filter(IngestJob.status == "queued")
                        .order_by(IngestJob.created_at.asc())
                        .limit(20)
                        .all()
                    )
                ]
                for job_id in candidate_ids:
                    changed = (
                        session.query(IngestJob)
                        .filter(
                            IngestJob.id == job_id,
                            IngestJob.status == "queued",
                        )
                        .update(
                            {
                                IngestJob.status: "running",
                                IngestJob.stage: "claimed",
                                IngestJob.owner: str(worker_id),
                                IngestJob.progress: case(
                                    (IngestJob.progress < 0.01, 0.01),
                                    else_=IngestJob.progress,
                                ),
                                IngestJob.updated_at: now,
                            },
                            synchronize_session=False,
                        )
                    )
                    if changed == 1:
                        row = session.get(IngestJob, job_id)
                        return _row_to_job(row) if row is not None else None
                return None
        except OperationalError as exc:
            last_error = exc
            if "locked" not in str(exc).lower() or attempt == 4:
                raise
            time.sleep(0.02 * (attempt + 1))
        finally:
            session.close()
    raise last_error or RuntimeError("无法领取入库任务")


def list_jobs(limit: int, status: Optional[str] = None) -> List[Dict[str, Any]]:
    session = SessionLocal()
    try:
        query = session.query(IngestJob)
        if status:
            query = query.filter(IngestJob.status == str(status))
        rows = (
            query.order_by(IngestJob.created_at.desc(), IngestJob.updated_at.desc())
            .limit(max(1, min(int(limit), 200)))
            .all()
        )
        return [_row_to_job(row) for row in rows]
    finally:
        session.close()


def stats() -> Dict[str, Any]:
    session = SessionLocal()
    try:
        rows = (
            session.query(IngestJob.status, func.count(IngestJob.id))
            .group_by(IngestJob.status)
            .all()
        )
        statuses = {str(status or "unknown"): int(count) for status, count in rows}
        total = sum(statuses.values())
        pending = sum(
            count
            for status, count in statuses.items()
            if status not in TERMINAL_STATUSES
        )
        return {"total": total, "pending": pending, "by_status": statuses}
    finally:
        session.close()


def interrupt_owner(owner_id: str, message: str) -> int:
    session = SessionLocal()
    try:
        with session.begin():
            rows = (
                session.query(IngestJob)
                .filter(
                    IngestJob.owner == owner_id,
                    ~IngestJob.status.in_(TERMINAL_STATUSES),
                )
                .all()
            )
            if not rows:
                return 0
            blob_ids = _blob_ids_from_rows(rows)
            changed = (
                session.query(IngestJob)
                .filter(
                    IngestJob.owner == owner_id,
                    ~IngestJob.status.in_(TERMINAL_STATUSES),
                )
                .update(
                    {
                        IngestJob.status: "interrupted",
                        IngestJob.stage: "interrupted",
                        IngestJob.error: message,
                        IngestJob.updated_at: time.time(),
                    },
                    synchronize_session=False,
                )
            )
            _discard_pending_blobs(session, blob_ids)
            return int(changed or 0)
    finally:
        session.close()


def write_worker_heartbeat(worker_id: str) -> None:
    now = time.time()
    session = SessionLocal()
    try:
        with session.begin():
            row = session.get(IngestWorkerHeartbeat, str(worker_id))
            if row is None:
                session.add(
                    IngestWorkerHeartbeat(
                        worker_id=str(worker_id),
                        updated_at=now,
                    )
                )
            else:
                row.updated_at = now
    finally:
        session.close()


def remove_worker_heartbeat(worker_id: str) -> None:
    """Remove a cleanly stopped worker's lease immediately."""
    session = SessionLocal()
    try:
        with session.begin():
            session.query(IngestWorkerHeartbeat).filter(
                IngestWorkerHeartbeat.worker_id == str(worker_id)
            ).delete(synchronize_session=False)
    finally:
        session.close()


def worker_health(max_age_seconds: float) -> Dict[str, Any]:
    session = SessionLocal()
    try:
        latest = session.query(func.max(IngestWorkerHeartbeat.updated_at)).scalar()
        if latest is None:
            return {"status": "missing", "mode": "worker", "backend": "sql"}
        now = time.time()
        age = max(0.0, now - float(latest))
        max_age = max(1.0, float(max_age_seconds))
        active = int(
            session.query(func.count(IngestWorkerHeartbeat.worker_id))
            .filter(IngestWorkerHeartbeat.updated_at >= now - max_age)
            .scalar()
            or 0
        )
        return {
            "status": "healthy" if age <= max_age else "stale",
            "mode": "worker",
            "backend": "sql",
            "age_seconds": round(age, 1),
            "active_workers": active,
        }
    finally:
        session.close()


__all__ = [
    "QueueFullError",
    "claim_next_job",
    "create_job",
    "get_job",
    "interrupt_owner",
    "list_jobs",
    "remove_worker_heartbeat",
    "stats",
    "update_job",
    "worker_health",
    "write_worker_heartbeat",
]
