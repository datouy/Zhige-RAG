"""SLA scanning, reminders, escalation and timeout handling for decisions."""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict

from sqlalchemy.orm import Session

from src.db.database import SessionLocal
from src.db.models import DecisionCase, User
from src.decision_cases import record_decision_event
from src.workflow_engine import enqueue_task
from src.utils import utcnow


ACTIVE_STATUSES = ("pending_review", "changes_requested", "approved", "executing")


def _sla_config() -> Dict[str, Any]:
    try:
        from api.deps import get_runtime_config

        return get_runtime_config().get("decision", {}).get("sla", {}) or {}
    except Exception:
        return {}


def _notification_payload(row: DecisionCase, event: str, message: str) -> Dict[str, Any]:
    return {
        "event": event,
        "message": message,
        "case_id": row.id,
        "title": row.title,
        "question": row.question,
        "status": row.status,
        "risk_level": row.risk_level,
        "assigned_to": row.assigned_to,
        "sla_due_at": row.sla_due_at.isoformat() if row.sla_due_at else None,
        "escalation_level": row.sla_escalation_level,
    }


def _queue_notification(
    db: Session, row: DecisionCase, *, event: str, message: str, suffix: str
) -> None:
    enqueue_task(
        db,
        task_type="decision.notify",
        payload=_notification_payload(row, event, message),
        dedupe_key=f"decision.notify:{row.id}:{suffix}",
        max_attempts=4,
        priority=20,
        commit=False,
    )


def _fallback_admin(db: Session) -> User | None:
    return (
        db.query(User)
        .filter(User.is_active.is_(True), User.is_admin.is_(True))
        .order_by(User.created_at.asc())
        .first()
    )


def _escalation_target(
    db: Session, row: DecisionCase, level: int
) -> tuple[str | None, Dict[str, Any] | None]:
    try:
        chain = json.loads(row.escalation_snapshot_json or "[]")
    except (TypeError, ValueError):
        chain = []
    if not isinstance(chain, list):
        return None, None
    eligible = [
        item
        for item in chain
        if isinstance(item, dict) and int(item.get("level") or 0) <= int(level)
    ]
    for target in reversed(eligible):
        assigned_to = str(target.get("assigned_to") or "").strip()
        if assigned_to:
            user = (
                db.query(User)
                .filter(User.id == assigned_to, User.is_active.is_(True))
                .first()
            )
            if user is not None:
                return user.id, target
        department = str(target.get("department") or "").strip()
        if department:
            user = (
                db.query(User)
                .filter(User.department == department, User.is_active.is_(True))
                .order_by(User.is_admin.desc(), User.created_at.asc())
                .first()
            )
            if user is not None:
                return user.id, target
    return None, None


def scan_decision_slas_once(
    *, now: datetime | None = None, cfg: Dict[str, Any] | None = None
) -> Dict[str, int]:
    """Scan active cases and enqueue reminder/escalation notifications.

    The scanner is idempotent: ledger events and task dedupe keys prevent the
    same reminder or escalation level from being emitted repeatedly.
    """
    now = now or utcnow()
    cfg = cfg if cfg is not None else _sla_config()
    if cfg.get("enabled", True) is False:
        return {"scanned": 0, "reminded": 0, "escalated": 0, "auto_closed": 0}
    reminder_minutes = max(0, int(cfg.get("reminder_minutes", 60) or 0))
    escalation_minutes = max(5, int(cfg.get("escalation_minutes", 60) or 60))
    max_level = max(1, int(cfg.get("max_escalation_level", 3) or 3))
    manual_after_level = max(1, int(cfg.get("manual_after_level", 1) or 1))
    auto_close_hours = float(cfg.get("auto_close_after_hours", 0) or 0)
    auto_close_status = str(cfg.get("auto_close_status", "failed"))

    db = SessionLocal()
    reminded = escalated = auto_closed = scanned = 0
    try:
        rows = (
            db.query(DecisionCase)
            .filter(
                DecisionCase.sla_due_at.isnot(None),
                DecisionCase.status.in_(ACTIVE_STATUSES),
            )
            .order_by(DecisionCase.sla_due_at.asc())
            .limit(int(cfg.get("scan_limit", 500) or 500))
            .all()
        )
        for row in rows:
            scanned += 1
            if not row.sla_due_at:
                continue
            elapsed_seconds = (now - row.sla_due_at).total_seconds()
            if -elapsed_seconds >= reminder_minutes * 60 and row.sla_last_notified_at is None:
                row.sla_last_notified_at = now
                record_decision_event(
                    db,
                    case_id=row.id,
                    event_type="sla.reminder",
                    actor_id=None,
                    actor_type="system",
                    summary="决策案例即将到期，已发出提醒",
                    payload={"due_at": row.sla_due_at.isoformat()},
                )
                _queue_notification(
                    db,
                    row,
                    event="decision.sla_reminder",
                    message="决策案例即将到达 SLA 截止时间",
                    suffix="reminder",
                )
                reminded += 1
            if elapsed_seconds < 0:
                continue
            level = min(max_level, 1 + int(elapsed_seconds // (escalation_minutes * 60)))
            if level > int(row.sla_escalation_level or 0):
                row.sla_escalation_level = level
                row.sla_last_notified_at = now
                target_id, target = _escalation_target(db, row, level)
                if target_id:
                    row.assigned_to = target_id
                elif not row.assigned_to or level >= manual_after_level:
                    admin = _fallback_admin(db)
                    if admin is not None:
                        row.assigned_to = admin.id
                if row.action_mode == "auto" and level >= manual_after_level:
                    row.action_mode = "manual"
                record_decision_event(
                    db,
                    case_id=row.id,
                    event_type="sla.escalated",
                    actor_id=None,
                    actor_type="system",
                    summary=f"SLA 逾期，升级到第 {level} 级",
                    payload={
                        "level": level,
                        "due_at": row.sla_due_at.isoformat(),
                        "assigned_to": row.assigned_to,
                        "action_mode": row.action_mode,
                        "escalation_target": target,
                    },
                )
                _queue_notification(
                    db,
                    row,
                    event="decision.sla_escalated",
                    message=f"决策案例已逾期，升级到第 {level} 级",
                    suffix=f"level:{level}",
                )
                escalated += 1

            if auto_close_hours > 0 and elapsed_seconds >= auto_close_hours * 3600:
                row.status = auto_close_status
                row.outcome_status = "inconclusive"
                row.outcome_summary = "SLA 超时，系统自动关闭"
                row.outcome_metrics_json = '{"sla_auto_closed": true}'
                row.executed_at = now
                record_decision_event(
                    db,
                    case_id=row.id,
                    event_type="sla.auto_closed",
                    actor_id=None,
                    actor_type="system",
                    summary="超过关闭时限，系统自动关闭案例",
                    payload={"closed_status": auto_close_status, "elapsed_hours": round(elapsed_seconds / 3600, 2)},
                )
                auto_closed += 1
        db.commit()
    finally:
        db.close()
    return {
        "scanned": scanned,
        "reminded": reminded,
        "escalated": escalated,
        "auto_closed": auto_closed,
    }


def next_sla_scan_delay_seconds(cfg: Dict[str, Any] | None = None) -> int:
    cfg = cfg if cfg is not None else _sla_config()
    return max(15, min(3600, int(cfg.get("scan_interval_seconds", 60) or 60)))


__all__ = ["next_sla_scan_delay_seconds", "scan_decision_slas_once"]
