"""Document ownership, review cadence and due-content reminders."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy.orm import Session

from src.db.models import DocumentRecord, GovernanceReminder, User
from src.utils import get_logger

logger = get_logger("governance_service")

# Multiple API replicas run the same reconciliation loop. A transaction-scoped
# PostgreSQL advisory lock lets exactly one of them reconcile a given cycle.
_GOVERNANCE_SYNC_LOCK_ID = 1566939267

REMINDER_LABELS = {
    "expiring": "即将过期",
    "expired": "已经过期",
    "overdue_review": "长期未复核",
    "index_failed": "索引失败",
}


def _owner_id(record: DocumentRecord) -> str:
    return str(record.responsible_user_id or record.user_id)


def _review_due_at(record: DocumentRecord) -> Optional[datetime]:
    interval = max(1, int(record.review_interval_days or 90))
    baseline = record.last_reviewed_at or record.last_indexed_at or record.created_at
    return baseline + timedelta(days=interval) if baseline else None


def _desired_reminders(
    record: DocumentRecord,
    *,
    now: datetime,
    warning_days: int,
) -> Dict[str, tuple[Optional[datetime], str]]:
    desired: Dict[str, tuple[Optional[datetime], str]] = {}
    if record.valid_until:
        if record.valid_until < now:
            desired["expired"] = (
                record.valid_until,
                f"《{record.title or record.source}》已于 {record.valid_until:%Y-%m-%d} 失效，请更新或下架。",
            )
        elif record.valid_until <= now + timedelta(days=max(1, warning_days)):
            desired["expiring"] = (
                record.valid_until,
                f"《{record.title or record.source}》将在 {record.valid_until:%Y-%m-%d} 失效，请安排复核。",
            )

    review_due = _review_due_at(record)
    if review_due and review_due <= now:
        desired["overdue_review"] = (
            review_due,
            f"《{record.title or record.source}》已超过 {int(record.review_interval_days or 90)} 天复核周期，请确认内容仍然有效。",
        )

    if str(record.index_status or "").lower() == "failed":
        desired["index_failed"] = (
            record.updated_at or now,
            f"《{record.title or record.source}》索引失败，请修复文件或重新索引。",
        )
    return desired


def sync_reminders(
    db: Session,
    records: Iterable[DocumentRecord],
    *,
    now: Optional[datetime] = None,
    warning_days: int = 30,
) -> List[GovernanceReminder]:
    """Reconcile open reminders with the current document state.

    Conditions that disappeared are resolved automatically; active conditions
    are upserted. Acknowledged reminders stay acknowledged until the underlying
    due date changes, avoiding a notification loop on every page refresh.
    """
    now = now or datetime.utcnow()
    active: List[GovernanceReminder] = []
    for record in records:
        desired = _desired_reminders(record, now=now, warning_days=warning_days)
        existing = {
            row.kind: row
            for row in db.query(GovernanceReminder)
            .filter(GovernanceReminder.document_id == record.id)
            .all()
        }
        for kind, row in existing.items():
            if kind not in desired and row.status in {"open", "acknowledged"}:
                row.status = "resolved"
        for kind, (due_at, message) in desired.items():
            row = existing.get(kind)
            assigned_to = _owner_id(record)
            if row is None:
                row = GovernanceReminder(
                    user_id=record.user_id,
                    kb_id=str(record.kb_id or ""),
                    document_id=record.id,
                    kind=kind,
                    assigned_to=assigned_to,
                    status="open",
                    due_at=due_at,
                    message=message,
                )
                db.add(row)
            else:
                changed_due = bool(due_at and row.due_at and due_at.date() != row.due_at.date())
                row.assigned_to = assigned_to
                row.due_at = due_at
                row.message = message
                if row.status == "resolved" or changed_due:
                    row.status = "open"
                    row.acknowledged_at = None
            active.append(row)
    db.flush()
    return active


def reminder_to_dict(row: GovernanceReminder, record: Optional[DocumentRecord]) -> Dict[str, Any]:
    return {
        "id": row.id,
        "kind": row.kind,
        "label": REMINDER_LABELS.get(row.kind, row.kind),
        "status": row.status,
        "assigned_to": row.assigned_to,
        "kb_id": row.kb_id,
        "document_id": row.document_id,
        "document_title": (record.title if record else None) or (record.source if record else None),
        "source": record.source if record else None,
        "due_at": row.due_at.isoformat() if row.due_at else None,
        "message": row.message,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "acknowledged_at": row.acknowledged_at.isoformat() if row.acknowledged_at else None,
    }


def available_responsible_users(db: Session, record: DocumentRecord) -> List[Dict[str, Any]]:
    """Return active users that can be assigned within the record's tenant.

    In local mode the owner is the only useful assignment target. Team mode
    exposes active users, while the route layer still enforces administrative
    access before accepting an assignment.
    """
    users = (
        db.query(User)
        .filter(User.is_active.is_(True))
        .order_by(User.username.asc())
        .all()
    )
    owner_id = record.user_id
    if len(users) <= 1:
        users = [row for row in users if row.id == owner_id] or users
    return [
        {
            "id": user.id,
            "username": user.username,
            "email": user.email,
            "department": user.department,
        }
        for user in users
    ]


def governance_summary(reminders: Iterable[GovernanceReminder], now: Optional[datetime] = None) -> Dict[str, Any]:
    now = now or datetime.utcnow()
    rows = list(reminders)
    counts = {kind: 0 for kind in REMINDER_LABELS}
    overdue = 0
    for row in rows:
        counts[row.kind] = counts.get(row.kind, 0) + 1
        if row.due_at and row.due_at <= now and row.status == "open":
            overdue += 1
    return {
        "total": len(rows),
        "unacknowledged": sum(1 for row in rows if row.status == "open"),
        "overdue": overdue,
        "by_kind": counts,
    }


def _try_acquire_governance_sync_lock(db: Session) -> bool:
    """Return whether this transaction owns the cluster-wide sync slot."""
    bind = db.get_bind()
    dialect = str(getattr(getattr(bind, "dialect", None), "name", "")).lower()
    if dialect != "postgresql":
        return True
    from sqlalchemy import text

    return bool(
        db.execute(
            text(f"SELECT pg_try_advisory_xact_lock({_GOVERNANCE_SYNC_LOCK_ID})")
        ).scalar()
    )


def sync_governance_once(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, int]:
    """Apply due-date status changes and reconcile reminders for all documents.

    This function owns its DB session so the app lifecycle can run it in a
    background thread. Updating vector metadata is best effort; the relational
    state remains authoritative and the next cycle retries the index patch.
    """
    from src.db.database import SessionLocal
    from src.db.models import KnowledgeBase
    from src.factories import TenantAwareFactory

    cfg = cfg or {}
    now = datetime.utcnow()
    warning_days = int((cfg.get("governance") or {}).get("expiry_warning_days", 30) or 30)
    db = SessionLocal()
    expired = 0
    reactivated = 0
    try:
        with db.begin():
            if not _try_acquire_governance_sync_lock(db):
                return {
                    "documents": 0,
                    "expired": 0,
                    "reactivated": 0,
                    "skipped": 1,
                }
            records = db.query(DocumentRecord).all()
            kb_by_id = {
                kb.id: kb
                for kb in db.query(KnowledgeBase)
                .filter(KnowledgeBase.id.in_({record.kb_id for record in records if record.kb_id}))
                .all()
            }
            for record in records:
                if not record.valid_until:
                    continue
                status_changed = False
                if record.valid_until <= now and record.doc_status == "active":
                    record.doc_status = "expired"
                    expired += 1
                    status_changed = True
                elif record.valid_until > now and record.doc_status == "expired" and record.current_version_id:
                    # A versioned document that received a new validity window after
                    # being expired can return to active automatically.
                    record.doc_status = "active"
                    reactivated += 1
                    status_changed = True

                if not status_changed:
                    continue
                kb = kb_by_id.get(record.kb_id)
                if kb is None:
                    continue
                store = TenantAwareFactory.get_chroma_store_by_name(kb.collection_name, cfg)
                from src.ingest_transaction import is_unified_store

                if is_unified_store(store):
                    # Never swallow a SQL error inside a PostgreSQL transaction:
                    # it would abort the whole transaction and hide the real cause.
                    store.update_metadata_for_source(
                        record.source,
                        {"doc_status": record.doc_status},
                        session=db,
                    )
                else:
                    try:
                        store.update_metadata_for_source(
                            record.source, {"doc_status": record.doc_status}
                        )
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "同步文档过期状态到向量库失败 %s: %s", record.source, exc
                        )
            sync_reminders(db, records, now=now, warning_days=warning_days)
        return {
            "documents": len(records),
            "expired": expired,
            "reactivated": reactivated,
            "skipped": 0,
        }
    except Exception:
        logger.exception("内容治理周期同步失败")
        raise
    finally:
        db.close()


__all__ = [
    "REMINDER_LABELS",
    "available_responsible_users",
    "governance_summary",
    "reminder_to_dict",
    "sync_reminders",
    "sync_governance_once",
]
