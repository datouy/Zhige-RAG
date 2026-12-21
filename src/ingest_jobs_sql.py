"""Relational storage for ingestion jobs and worker leases.

The public facade remains :mod:`src.ingest_jobs`; callers and historical JSON
files do not need to know which backend is active.  Every mutation is a short
database transaction.  Claiming a queued row uses ``UPDATE ... WHERE
status='queued'`` so two workers racing on the same candidate cannot both win.
"""
from __future__ import annotations

import json
import time
import uuid
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import case, func
from sqlalchemy.exc import OperationalError

from src.db.database import SessionLocal
from src.db.models import IngestJob, IngestWorkerHeartbeat

TERMINAL_STATUSES = frozenset({"done", "failed", "interrupted"})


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


def _normalize(session: Any, stale_seconds: int) -> int:
    cutoff = time.time() - max(60, int(stale_seconds))
    return (
        session.query(IngestJob)
        .filter(
            ~IngestJob.status.in_(TERMINAL_STATUSES),
            IngestJob.updated_at < cutoff,
        )
        .update(
            {
                IngestJob.status: "interrupted",
                IngestJob.stage: "interrupted",
                IngestJob.error: (
                    f"任务超过 {max(60, int(stale_seconds))} 秒无进度更新，"
                    "执行进程可能已退出"
                ),
                IngestJob.updated_at: time.time(),
            },
            synchronize_session=False,
        )
    )


def create_job(
    kind: str,
    label: str,
    meta: Optional[Dict[str, Any]],
    *,
    owner_id: str,
    max_jobs: int,
    max_pending: int,
    stale_seconds: int,
) -> str:
    job_id = uuid.uuid4().hex[:12]
    now = time.time()
    session = SessionLocal()
    try:
        with session.begin():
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
                remaining = int(
                    session.query(func.count(IngestJob.id)).scalar() or 0
                )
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
        return job_id
    finally:
        session.close()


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
            return (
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
    "stats",
    "update_job",
    "worker_health",
    "write_worker_heartbeat",
]
