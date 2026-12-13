"""Persistent, database-backed task queue and event workflow engine.

This is intentionally small enough to run beside the existing single-process
deployment, while using compare-and-set claiming so multiple API replicas do not
normally execute the same task. PostgreSQL deployments gain ``SKIP LOCKED``;
SQLite remains suitable for local mode.
"""
from __future__ import annotations

import json
import os
import socket
import uuid
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, Optional

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from src.db.database import SessionLocal
from src.db.models import DecisionCase, WorkflowTask
from src.utils import get_logger, utcnow


logger = get_logger("workflow")
Handler = Callable[[Session, Dict[str, Any], str], Dict[str, Any]]
_HANDLERS: Dict[str, Handler] = {}


def register_handler(task_type: str, handler: Handler) -> None:
    _HANDLERS[task_type] = handler


def enqueue_task(
    db: Session,
    *,
    task_type: str,
    payload: Optional[Dict[str, Any]] = None,
    dedupe_key: Optional[str] = None,
    available_at: Optional[datetime] = None,
    max_attempts: int = 3,
    priority: int = 100,
    commit: bool = True,
) -> WorkflowTask:
    task_type = (task_type or "").strip()
    if not task_type:
        raise ValueError("task_type 不能为空")
    if dedupe_key:
        existing = (
            db.query(WorkflowTask)
            .filter(WorkflowTask.dedupe_key == dedupe_key)
            .first()
        )
        if existing is not None:
            return existing
    task = WorkflowTask(
        id=str(uuid.uuid4()),
        task_type=task_type,
        dedupe_key=(dedupe_key or "").strip()[:180] or None,
        payload_json=json.dumps(payload or {}, ensure_ascii=False, default=str),
        status="pending",
        priority=int(priority),
        max_attempts=max(1, int(max_attempts)),
        available_at=available_at or utcnow(),
    )
    db.add(task)
    if commit:
        db.commit()
        db.refresh(task)
    return task


def _claim_next(db: Session, worker_id: str) -> Optional[WorkflowTask]:
    now = utcnow()
    query = (
        db.query(WorkflowTask)
        .filter(
            WorkflowTask.status.in_(["pending", "retry"]),
            WorkflowTask.available_at <= now,
        )
        .order_by(WorkflowTask.priority.asc(), WorkflowTask.available_at.asc())
    )
    try:
        task = query.with_for_update(skip_locked=True).first()
    except Exception:
        task = query.first()
    if task is None:
        return None
    previous = task.status
    updated = (
        db.query(WorkflowTask)
        .filter(WorkflowTask.id == task.id, WorkflowTask.status == previous)
        .update(
            {
                WorkflowTask.status: "running",
                WorkflowTask.locked_by: worker_id,
                WorkflowTask.locked_at: now,
                WorkflowTask.attempts: WorkflowTask.attempts + 1,
                WorkflowTask.updated_at: now,
            },
            synchronize_session=False,
        )
    )
    db.commit()
    if updated != 1:
        return None
    return db.query(WorkflowTask).filter(WorkflowTask.id == task.id).first()


def _complete(db: Session, task: WorkflowTask, result: Dict[str, Any]) -> None:
    task.status = "completed"
    task.result_json = json.dumps(result or {}, ensure_ascii=False, default=str)[:32000]
    task.locked_by = None
    task.locked_at = None
    task.last_error = None
    db.commit()


def _fail(db: Session, task: WorkflowTask, error: str) -> None:
    task.last_error = (error or "unknown error")[:4000]
    task.locked_by = None
    task.locked_at = None
    if int(task.attempts or 0) >= int(task.max_attempts or 1):
        task.status = "dead_letter"
    else:
        task.status = "retry"
        backoff = min(3600, 2 ** max(1, int(task.attempts or 1)) * 15)
        task.available_at = utcnow() + timedelta(seconds=backoff)
    db.commit()


def _ensure_handlers() -> None:
    if _HANDLERS:
        return
    register_handler("decision.execute", _handle_decision_execute)
    register_handler("decision.notify", _handle_decision_notify)
    register_handler("decision.compensate", _handle_decision_compensate)
    register_handler("decision.organization_memory", _handle_organization_memory)


def _payload(task: WorkflowTask) -> Dict[str, Any]:
    try:
        value = json.loads(task.payload_json or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _handle_decision_execute(db: Session, payload: Dict[str, Any], _: str) -> Dict[str, Any]:
    from src.decision_execution import execute_decision_case

    case_id = str(payload.get("case_id") or "")
    row = db.query(DecisionCase).filter(DecisionCase.id == case_id).first()
    if row is None:
        raise ValueError("决策案例不存在")
    if row.execution_status == "succeeded":
        return {"case_id": case_id, "skipped": "already_succeeded"}
    execute_decision_case(
        db,
        row=row,
        actor_id=payload.get("actor_id"),
        adapter_name=payload.get("adapter"),
        idempotency_key=payload.get("idempotency_key"),
    )
    if row.execution_status != "succeeded":
        raise RuntimeError(row.execution_last_error or "执行失败")
    return {"case_id": case_id, "execution_status": row.execution_status}


def _handle_decision_notify(db: Session, payload: Dict[str, Any], _: str) -> Dict[str, Any]:
    import httpx

    url = (
        payload.get("webhook_url")
        or os.getenv("ZHIGE_DECISION_NOTIFICATION_WEBHOOK", "").strip()
    )
    if not url:
        # A durable event is already in the decision ledger. Returning success
        # avoids an unbounded retry loop when no external channel is configured.
        return {"delivered": False, "reason": "notification_webhook_not_configured"}
    response = httpx.post(str(url), json=payload, timeout=15.0)
    if response.status_code < 200 or response.status_code >= 300:
        raise RuntimeError(f"通知失败: HTTP {response.status_code}")
    return {"delivered": True, "status_code": response.status_code}


def _handle_decision_compensate(db: Session, payload: Dict[str, Any], _: str) -> Dict[str, Any]:
    from src.decision_execution import compensate_decision_case

    case_id = str(payload.get("case_id") or "")
    row = db.query(DecisionCase).filter(DecisionCase.id == case_id).first()
    if row is None:
        raise ValueError("决策案例不存在")
    compensate_decision_case(
        db,
        row=row,
        actor_id=payload.get("actor_id"),
        reason=str(payload.get("reason") or "workflow_compensation"),
    )
    return {"case_id": case_id, "compensated": True}


def _handle_organization_memory(db: Session, payload: Dict[str, Any], _: str) -> Dict[str, Any]:
    from src.organization_memory import capture_decision_learning

    case_id = str(payload.get("case_id") or "")
    row = db.query(DecisionCase).filter(DecisionCase.id == case_id).first()
    if row is None:
        raise ValueError("决策案例不存在")
    return capture_decision_learning(db, row=row, commit=True)


def process_due_tasks(*, limit: int = 20, worker_id: Optional[str] = None) -> int:
    """Process a bounded batch. Returns the number of attempted tasks."""
    _ensure_handlers()
    worker = worker_id or f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
    attempted = 0
    for _ in range(max(1, min(limit, 200))):
        db = SessionLocal()
        try:
            task = _claim_next(db, worker)
            if task is None:
                return attempted
            attempted += 1
            handler = _HANDLERS.get(task.task_type)
            if handler is None:
                _fail(db, task, f"未注册任务处理器: {task.task_type}")
                continue
            try:
                result = handler(db, _payload(task), worker)
                _complete(db, task, result)
            except Exception as exc:  # noqa: BLE001 - failures are durable queue state
                logger.warning("工作流任务 %s 执行失败: %s", task.id, exc)
                _fail(db, task, f"{type(exc).__name__}: {exc}")
        finally:
            db.close()
    return attempted


def reconcile_decision_work(db: Session) -> Dict[str, int]:
    """Create execution tasks for approved auto cases and recover stale leases."""
    from src.decision_execution import _config

    now = utcnow()
    stale_before = now - timedelta(minutes=max(1, int(os.getenv("ZHIGE_WORKFLOW_LEASE_MINUTES", "15"))))
    recovered = (
        db.query(WorkflowTask)
        .filter(WorkflowTask.status == "running", WorkflowTask.locked_at < stale_before)
        .update(
            {
                WorkflowTask.status: "retry",
                WorkflowTask.locked_by: None,
                WorkflowTask.locked_at: None,
                WorkflowTask.available_at: now,
                WorkflowTask.last_error: "worker lease expired",
            },
            synchronize_session=False,
        )
    )
    default_adapter = str(_config().get("default_adapter") or "").strip()
    pending_cases = (
        db.query(DecisionCase)
        .filter(
            DecisionCase.status == "approved",
            DecisionCase.action_mode == "auto",
            or_(
                DecisionCase.execution_status.is_(None),
                DecisionCase.execution_status.in_(["pending", "failed"]),
            ),
            or_(DecisionCase.execution_adapter.isnot(None), and_(default_adapter != "", True)),
        )
        .limit(200)
        .all()
    )
    queued = 0
    for row in pending_cases:
        adapter = row.execution_adapter or default_adapter
        if not adapter:
            continue
        dedupe = f"decision.execute:{row.id}"
        if (
            db.query(WorkflowTask)
            .filter(WorkflowTask.dedupe_key == dedupe)
            .first()
            is not None
        ):
            continue
        enqueue_task(
            db,
            task_type="decision.execute",
            payload={"case_id": row.id, "adapter": adapter},
            dedupe_key=dedupe,
            max_attempts=5,
            priority=10,
            commit=False,
        )
        queued += 1
    db.commit()
    return {"recovered": int(recovered), "queued_executions": queued}


def task_to_dict(task: WorkflowTask) -> Dict[str, Any]:
    try:
        payload = json.loads(task.payload_json or "{}")
    except (TypeError, ValueError):
        payload = {}
    try:
        result = json.loads(task.result_json or "{}")
    except (TypeError, ValueError):
        result = {}
    return {
        "id": task.id,
        "task_type": task.task_type,
        "dedupe_key": task.dedupe_key,
        "status": task.status,
        "priority": task.priority,
        "attempts": task.attempts,
        "max_attempts": task.max_attempts,
        "available_at": task.available_at.isoformat() if task.available_at else None,
        "locked_by": task.locked_by,
        "last_error": task.last_error,
        "payload": payload,
        "result": result,
        "created_at": task.created_at.isoformat() if task.created_at else None,
    }


__all__ = [
    "enqueue_task",
    "process_due_tasks",
    "reconcile_decision_work",
    "register_handler",
    "task_to_dict",
]
