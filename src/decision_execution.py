"""Execution adapters for approved decision cases.

The adapter layer deliberately stores no credentials in database rows. Connector
URLs and secrets live in configuration / environment variables, while each case
stores only an adapter name, a business payload, an idempotency key and a
redacted receipt. Any order, CRM, procurement or contract system can be wired
through an HTTP adapter without changing decision-domain code.
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Callable, Dict, Optional

import httpx
from sqlalchemy.orm import Session

from src.db.models import DecisionCase
from src.decision_cases import (
    DecisionCaseError,
    record_decision_event,
)
from src.utils import utcnow


_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


class DecisionExecutionError(RuntimeError):
    """Raised when an external execution cannot be completed."""


def _resolve_env(value: Any) -> Any:
    if isinstance(value, str):
        def replace(match: re.Match[str]) -> str:
            name, default = match.group(1), match.group(2) or ""
            return os.getenv(name, default)

        return _ENV_PATTERN.sub(replace, value)
    if isinstance(value, dict):
        return {key: _resolve_env(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_resolve_env(item) for item in value]
    return value


def _config() -> Dict[str, Any]:
    try:
        from api.deps import get_runtime_config

        cfg = get_runtime_config().get("decision", {}) or {}
    except Exception:
        cfg = {}
    return _resolve_env((cfg.get("execution", {}) or {}))


def execute_decision_case(
    db: Session,
    *,
    row: DecisionCase,
    actor_id: Optional[str] = None,
    adapter_name: Optional[str] = None,
    payload: Optional[Dict[str, Any]] = None,
    idempotency_key: Optional[str] = None,
    transport: Optional[Callable[..., Any]] = None,
) -> DecisionCase:
    """Execute an approved case through a configured HTTP business adapter.

    ``transport`` is injectable for tests and embedded deployments. The default
    transport is ``httpx.request``. Retries are managed by the workflow task
    queue so transport failures remain visible and recoverable.
    """
    if row.status not in {"approved", "executing", "failed"}:
        raise DecisionCaseError("只有已批准案例可以执行业务动作")
    if row.action_mode == "blocked":
        raise DecisionCaseError("该案例被策略阻断，不能自动执行")

    cfg = _config()
    name = (adapter_name or row.execution_adapter or cfg.get("default_adapter") or "").strip()
    if not name:
        raise DecisionExecutionError("未配置执行适配器")
    adapters = cfg.get("adapters", {}) or {}
    adapter = adapters.get(name)
    if not isinstance(adapter, dict):
        raise DecisionExecutionError(f"执行适配器不存在: {name}")

    if not row.execution_idempotency_key:
        row.execution_idempotency_key = (
            (idempotency_key or f"decision:{row.id}").strip()[:128]
        )
    business_payload = dict(row.execution_payload_json and json.loads(row.execution_payload_json) or {})
    if payload:
        business_payload.update(payload)
    business_payload.setdefault("case_id", row.id)
    business_payload.setdefault("decision_type", row.decision_type)
    business_payload.setdefault("recommendation", row.recommendation or "")
    business_payload.setdefault("approved_by", row.reviewed_by)
    business_payload.setdefault("idempotency_key", row.execution_idempotency_key)
    row.execution_adapter = name
    row.execution_payload_json = json.dumps(business_payload, ensure_ascii=False)
    row.execution_attempts = int(row.execution_attempts or 0) + 1
    row.execution_status = "executing"
    row.execution_last_error = None
    row.execution_next_retry_at = None
    row.status = "executing"
    record_decision_event(
        db,
        case_id=row.id,
        event_type="execution.started",
        actor_id=actor_id,
        actor_type="system" if actor_id is None else "user",
        summary=f"通过 {name} 执行业务动作",
        payload={"attempt": row.execution_attempts, "adapter": name},
    )
    db.commit()

    url = str(adapter.get("url") or "").strip()
    if not url:
        error = "执行适配器 URL 未配置"
        return _mark_failure(db, row, error)
    method = str(adapter.get("method") or "POST").upper()
    headers = {
        "Content-Type": "application/json",
        "Idempotency-Key": row.execution_idempotency_key,
        "X-Zhige-Decision-Case": row.id,
    }
    headers.update({str(k): str(v) for k, v in (adapter.get("headers") or {}).items()})
    timeout = float(adapter.get("timeout", 15.0) or 15.0)
    call = transport or httpx.request
    try:
        response = call(
            method,
            url,
            headers=headers,
            json=business_payload,
            timeout=timeout,
        )
        status_code = int(getattr(response, "status_code", 0) or 0)
        raw_text = str(getattr(response, "text", ""))[:16000]
        if status_code < 200 or status_code >= 300:
            return _mark_failure(
                db,
                row,
                f"业务系统返回 HTTP {status_code}",
                receipt={"status_code": status_code, "body": raw_text},
            )
        try:
            body: Any = response.json()
        except Exception:
            body = raw_text
        receipt = {
            "status_code": status_code,
            "adapter": name,
            "received_at": utcnow().isoformat(),
            "idempotency_key": row.execution_idempotency_key,
            "body": body,
        }
        row.execution_receipt_json = json.dumps(receipt, ensure_ascii=False, default=str)[:32000]
        row.execution_status = "succeeded"
        row.status = "executing"
        record_decision_event(
            db,
            case_id=row.id,
            event_type="execution.succeeded",
            actor_id=actor_id,
            actor_type="system" if actor_id is None else "user",
            summary=f"{name} 执行成功",
            payload={"status_code": status_code, "adapter": name},
        )
        db.commit()
        db.refresh(row)
        return row
    except Exception as exc:  # noqa: BLE001 - persisted as a retryable failure
        return _mark_failure(db, row, f"执行适配器调用失败: {type(exc).__name__}")


def _mark_failure(
    db: Session,
    row: DecisionCase,
    message: str,
    *,
    receipt: Optional[Dict[str, Any]] = None,
) -> DecisionCase:
    row.execution_status = "failed"
    row.execution_last_error = message[:4000]
    row.status = "approved"
    if receipt:
        row.execution_receipt_json = json.dumps(
            receipt, ensure_ascii=False, default=str
        )[:32000]
    record_decision_event(
        db,
        case_id=row.id,
        event_type="execution.failed",
        actor_id=None,
        actor_type="system",
        summary=message[:500],
        payload={"attempt": row.execution_attempts, "receipt": receipt or {}},
    )
    db.commit()
    db.refresh(row)
    return row


def compensate_decision_case(
    db: Session,
    *,
    row: DecisionCase,
    actor_id: Optional[str],
    reason: str,
    transport: Optional[Callable[..., Any]] = None,
) -> DecisionCase:
    """Invoke the adapter's compensating action after a completed execution."""
    cfg = _config()
    name = (row.execution_adapter or cfg.get("default_adapter") or "").strip()
    adapter = (cfg.get("adapters", {}) or {}).get(name)
    if not isinstance(adapter, dict) or not adapter.get("compensation_url"):
        raise DecisionExecutionError("该执行适配器未配置补偿动作")
    payload = {
        "case_id": row.id,
        "idempotency_key": f"compensate:{row.execution_idempotency_key or row.id}",
        "original_receipt": json.loads(row.execution_receipt_json or "{}"),
        "reason": (reason or "").strip()[:4000],
    }
    headers = {
        "Content-Type": "application/json",
        "Idempotency-Key": payload["idempotency_key"],
    }
    headers.update({str(k): str(v) for k, v in (adapter.get("headers") or {}).items()})
    call = transport or httpx.request
    try:
        response = call(
            str(adapter.get("compensation_method") or "POST").upper(),
            str(adapter["compensation_url"]),
            headers=headers,
            json=payload,
            timeout=float(adapter.get("timeout", 15.0) or 15.0),
        )
        status_code = int(getattr(response, "status_code", 0) or 0)
        if status_code < 200 or status_code >= 300:
            raise DecisionExecutionError(f"补偿接口返回 HTTP {status_code}")
        try:
            body = response.json()
        except Exception:
            body = str(getattr(response, "text", ""))[:16000]
        row.compensation_receipt_json = json.dumps(
            {"status_code": status_code, "body": body, "received_at": utcnow().isoformat()},
            ensure_ascii=False,
            default=str,
        )[:32000]
        row.compensated_at = utcnow()
        record_decision_event(
            db,
            case_id=row.id,
            event_type="execution.compensated",
            actor_id=actor_id,
            summary="业务动作已补偿",
            payload={"reason": reason, "status_code": status_code},
        )
        db.commit()
        db.refresh(row)
        return row
    except Exception as exc:  # noqa: BLE001
        record_decision_event(
            db,
            case_id=row.id,
            event_type="execution.compensation_failed",
            actor_id=actor_id,
            summary="业务补偿失败",
            payload={"error": f"{type(exc).__name__}: {exc}", "reason": reason},
        )
        db.commit()
        if isinstance(exc, DecisionExecutionError):
            raise
        raise DecisionExecutionError("业务补偿调用失败") from exc


def configured_adapter_names() -> list[str]:
    return sorted((_config().get("adapters", {}) or {}).keys())


__all__ = [
    "DecisionExecutionError",
    "compensate_decision_case",
    "configured_adapter_names",
    "execute_decision_case",
]
