"""Isolated durable ingestion worker.

The API persists jobs and never parses, OCRs, embeds or writes vectors when
``INGEST_EXECUTION_MODE=worker``. A separately managed process claims jobs
through the configured durable store (JSON file or relational database), so a
large PDF cannot starve health checks or request handling in the API workers.
"""
from __future__ import annotations

import os
import signal
import socket
import threading
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from src.ingest_jobs import (
    claim_next_job,
    execution_mode,
    interrupt_owner,
    job_backend,
    remove_worker_heartbeat,
    update_job,
    write_worker_heartbeat,
)
from src.utils import get_logger

logger = get_logger("ingest_worker")

WORKER_ID = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
_DATABASE_READY = False


def _ensure_job_database() -> None:
    """Initialize relational job tables for standalone ``--once`` workers."""
    global _DATABASE_READY
    if _DATABASE_READY or job_backend() != "sql":
        return
    from src.db.database import init_db

    init_db()
    _DATABASE_READY = True


def _reporter(job_id: str) -> Callable[[float, str], None]:
    def report(progress: float, stage: str) -> None:
        update_job(
            job_id,
            progress=max(0.0, min(1.0, float(progress))),
            stage=str(stage),
            owner=WORKER_ID,
        )

    return report


def _runtime(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if cfg is not None:
        return cfg
    from api.deps import get_runtime_config

    return dict(get_runtime_config())


def _kb_from_job(job: Dict[str, Any]) -> Dict[str, Any]:
    meta = dict(job.get("meta") or {})
    kb_id = str(meta.get("kb_id") or "")
    collection_name = str(meta.get("collection_name") or "")
    owner_id = str(meta.get("owner_id") or meta.get("user_id") or "")
    if not kb_id or not collection_name or not owner_id:
        raise ValueError("任务缺少 kb_id、collection_name 或 owner_id")
    return {
        "id": kb_id,
        "name": str(meta.get("kb_name") or ""),
        "collection_name": collection_name,
        "owner_id": owner_id,
        "access_role": "editor",
    }


def _store_for(job: Dict[str, Any], cfg: Dict[str, Any]) -> tuple[Dict[str, Any], Any]:
    from src.factories import TenantAwareFactory

    kb = _kb_from_job(job)
    return kb, TenantAwareFactory.get_chroma_store_by_name(
        kb["collection_name"], cfg
    )


def _ingest_file(job: Dict[str, Any], report: Callable[[float, str], None]) -> Dict[str, Any]:
    from api.routes.chat import (
        _ingest_guard_provider,
        _maybe_trigger_kg_build,
    )
    from api.routes.chat_ingest import _replace_changed_sources
    from api.deps import get_splitter
    from src.data_quality import run_data_pipeline
    from src.acl import apply_acl_template
    from src.document_loader import load_document
    from src.document_meta import enrich_file

    cfg = _runtime()
    kb, store = _store_for(job, cfg)
    meta = dict(job.get("meta") or {})
    acl_policy = meta.get("acl_template") if isinstance(meta.get("acl_template"), dict) else None
    blob_id = str(meta.get("blob_id") or "")
    path = Path(str(meta.get("path") or ""))
    if not blob_id and not path.is_file():
        raise FileNotFoundError("待入库文件不存在或已被清理")

    report(0.1, "parse")
    loader = cfg.get("document_loader") or {}
    ocr_cfg = loader.get("ocr") or {}
    xiaomi_cfg = loader.get("xiaomi") or {}
    vision_cfg = loader.get("vision") or {}
    from contextlib import nullcontext

    if blob_id:
        from src.db.database import SessionLocal
        from src.raw_storage import get_blob, materialize_blob

        blob_db = SessionLocal()
        try:
            blob_row = get_blob(blob_db, blob_id)
            if blob_row is None:
                raise FileNotFoundError(f"待入库原始文件不存在: {blob_id}")
            blob_bytes = bytes(blob_row.content or b"")
            blob_name = blob_row.source or str(meta.get("original_name") or "document")
        finally:
            blob_db.close()
        parse_ctx = materialize_blob(blob_bytes, blob_name)
    else:
        parse_ctx = nullcontext(path)
    with parse_ctx as parse_path:
        docs = enrich_file(
            parse_path,
            default_acl=(
                acl_policy["acl"]
                if acl_policy
                else (cfg.get("data_quality") or {}).get("default_acl", "*")
            ),
            ocr_cfg=ocr_cfg,
            xiaomi_cfg=xiaomi_cfg,
            vision_cfg=vision_cfg,
        )
        if not docs:
            docs = load_document(
                parse_path,
                pdf_engine=loader.get("pdf_engine", "pdfplumber"),
                encoding=loader.get("encoding", "utf-8"),
                ocr_cfg=ocr_cfg,
                xiaomi_cfg=xiaomi_cfg,
                vision_cfg=vision_cfg,
            )
        if acl_policy:
            apply_acl_template(docs, acl_policy)
        chunks, data_report = run_data_pipeline(
            docs,
            cfg,
            get_splitter(cfg),
            decision_provider=_ingest_guard_provider(cfg),
        )
        if acl_policy:
            apply_acl_template(chunks, acl_policy)
    data_report["docs"] = len(docs)
    if blob_id:
        data_report["raw_blob_id"] = blob_id
    if not chunks:
        raise RuntimeError(f"文件解析后没有可用内容: {data_report.get('gate', {})}")
    for chunk in chunks:
        chunk.metadata["kb_id"] = kb["id"]
    if meta.get("require_review"):
        from api.routes.chat_ingest import _stage_document_versions

        report(0.55, "stage_review")
        versions = _stage_document_versions(
            kb["owner_id"],
            kb["id"],
            chunks,
            actor_id=str(meta.get("actor_id") or kb["owner_id"]),
            change_note=str(meta.get("change_note") or ""),
            report=data_report,
        )
        return {
            "filename": str(meta.get("original_name") or path.name),
            "docs": len(docs),
            "chunks": len(chunks),
            "ingested": 0,
            "changed": 0,
            "unchanged": 0,
            "status": "pending_review",
            "versions": versions,
            "kb_id": kb["id"],
            "data_quality": data_report,
        }
    report(0.55, "upsert")
    inserted, incremental = _replace_changed_sources(
        store=store,
        user_id=kb["owner_id"],
        kb_id=kb["id"],
        chunks=chunks,
        report=data_report,
    )
    report(0.95, "invalidate")
    try:
        from api.deps import get_runtime_pipeline

        get_runtime_pipeline(user_id=kb["owner_id"], kb=kb).invalidate_answer_cache()
    except Exception:
        logger.debug("worker cache invalidation failed", exc_info=True)
    _maybe_trigger_kg_build(
        kb["owner_id"], cfg,
        collection_name=kb["collection_name"], kb_id=kb["id"],
    )
    return {
        "filename": str(meta.get("original_name") or path.name),
        "docs": len(docs),
        "chunks": len(chunks),
        "ingested": inserted,
        "changed": incremental["changed"],
        "unchanged": incremental["unchanged"],
        "kb_id": kb["id"],
        "data_quality": data_report,
    }


def _ingest_url(job: Dict[str, Any], report: Callable[[float, str], None]) -> Dict[str, Any]:
    from api.routes.chat import (
        _ingest_guard_provider,
        _maybe_trigger_kg_build,
    )
    from api.routes.chat_ingest import _replace_changed_sources
    from api.deps import get_splitter
    from src.data_quality import run_data_pipeline
    from src.document_loader import Document
    from src.web_search import fetch_page_for_ingest
    from src.acl import apply_acl_template

    cfg = _runtime()
    kb, store = _store_for(job, cfg)
    meta = dict(job.get("meta") or {})
    acl_policy = meta.get("acl_template") if isinstance(meta.get("acl_template"), dict) else None
    url = str(meta.get("url") or "")
    if not url:
        raise ValueError("网页任务缺少 URL")
    url_cfg = (cfg.get("document_loader") or {}).get("url") or {}
    report(0.1, "fetch")
    page = fetch_page_for_ingest(
        cfg,
        url,
        timeout=float(meta.get("timeout") or 15.0),
        max_bytes=int(url_cfg.get("max_bytes", 5 * 1024 * 1024)),
        allow_private=bool(url_cfg.get("allow_private", False)),
        max_chars=int(url_cfg.get("max_chars", 200000)),
    )
    title = str(meta.get("title") or page.get("title") or page["url"]).strip()
    source = page.get("final_url") or page["url"]
    docs = [
        Document(
            page=1,
            content=page["text"],
            metadata={
                "source": source,
                "filepath": source,
                "filename": title,
                "title": title,
                "ext": ".url",
                "url": page["url"],
                "final_url": source,
                "extractor": page.get("extractor", "builtin"),
                "doc_status": "active",
                "acl": acl_policy["acl"] if acl_policy else (cfg.get("data_quality") or {}).get("default_acl", "*"),
            },
        )
    ]
    if acl_policy:
        apply_acl_template(docs, acl_policy)
    report(0.4, "chunk")
    chunks, data_report = run_data_pipeline(
        docs,
        cfg,
        get_splitter(cfg),
        decision_provider=_ingest_guard_provider(cfg),
    )
    if acl_policy:
        apply_acl_template(chunks, acl_policy)
    data_report["docs"] = 1
    if not chunks:
        raise RuntimeError("网页正文为空，无法入库")
    for chunk in chunks:
        chunk.metadata["kb_id"] = kb["id"]
    report(0.7, "upsert")
    inserted, incremental = _replace_changed_sources(
        store=store,
        user_id=kb["owner_id"],
        kb_id=kb["id"],
        chunks=chunks,
        report=data_report,
    )
    try:
        from api.deps import get_runtime_pipeline

        get_runtime_pipeline(user_id=kb["owner_id"], kb=kb).invalidate_answer_cache()
    except Exception:
        logger.debug("worker cache invalidation failed", exc_info=True)
    _maybe_trigger_kg_build(
        kb["owner_id"], cfg,
        collection_name=kb["collection_name"], kb_id=kb["id"],
    )
    return {
        "url": page["url"],
        "final_url": source,
        "title": title,
        "chars": int(page["chars"]),
        "extractor": page.get("extractor", "builtin"),
        "docs": 1,
        "chunks": len(chunks),
        "ingested": inserted,
        "changed": incremental["changed"],
        "unchanged": incremental["unchanged"],
        "kb_id": kb["id"],
    }


def _ingest_dir(job: Dict[str, Any], report: Callable[[float, str], None]) -> Dict[str, Any]:
    from api.routes.chat import (
        _ingest_guard_provider,
        _maybe_trigger_kg_build,
    )
    from api.routes.chat_ingest import _replace_changed_sources
    from api.deps import get_splitter
    from src.data_quality import run_data_pipeline
    from src.document_loader import load_directory
    from src.document_meta import enrich_directory
    from src.acl import apply_acl_template

    cfg = _runtime()
    kb, store = _store_for(job, cfg)
    meta = dict(job.get("meta") or {})
    acl_policy = meta.get("acl_template") if isinstance(meta.get("acl_template"), dict) else None
    target = Path(str(meta.get("dir") or ""))
    if not target.is_dir():
        raise FileNotFoundError("批量入库目录不存在")
    loader = cfg.get("document_loader") or {}
    report(0.1, "parse")
    docs = enrich_directory(
        str(target),
        default_acl=(
            acl_policy["acl"]
            if acl_policy
            else (cfg.get("data_quality") or {}).get("default_acl", "*")
        ),
        recursive=bool(meta.get("recursive", True)),
        ocr_cfg=loader.get("ocr") or {},
        xiaomi_cfg=loader.get("xiaomi") or {},
        vision_cfg=loader.get("vision") or {},
    )
    if not docs:
        docs = load_directory(
            str(target),
            pdf_engine=loader.get("pdf_engine", "pdfplumber"),
            recursive=bool(meta.get("recursive", True)),
            ocr_cfg=loader.get("ocr") or {},
            xiaomi_cfg=loader.get("xiaomi") or {},
            vision_cfg=loader.get("vision") or {},
            encoding=loader.get("encoding", "utf-8"),
        )
    if acl_policy:
        apply_acl_template(docs, acl_policy)
    chunks, data_report = run_data_pipeline(
        docs,
        cfg,
        get_splitter(cfg),
        decision_provider=_ingest_guard_provider(cfg),
    )
    if acl_policy:
        apply_acl_template(chunks, acl_policy)
    data_report["docs"] = len(docs)
    if not chunks:
        raise RuntimeError("目录中没有可入库内容")
    for chunk in chunks:
        chunk.metadata["kb_id"] = kb["id"]
    report(0.6, "upsert")
    inserted, incremental = _replace_changed_sources(
        store=store,
        user_id=kb["owner_id"],
        kb_id=kb["id"],
        chunks=chunks,
        report=data_report,
    )
    try:
        from api.deps import get_runtime_pipeline

        get_runtime_pipeline(user_id=kb["owner_id"], kb=kb).invalidate_answer_cache()
    except Exception:
        logger.debug("worker cache invalidation failed", exc_info=True)
    _maybe_trigger_kg_build(
        kb["owner_id"], cfg,
        collection_name=kb["collection_name"], kb_id=kb["id"],
    )
    return {
        "dir": str(target),
        "docs": len(docs),
        "chunks": len(chunks),
        "ingested": inserted,
        "changed": incremental["changed"],
        "unchanged": incremental["unchanged"],
        "kb_id": kb["id"],
        "data_quality": data_report,
    }


def _build_kg(job: Dict[str, Any], report: Callable[[float, str], None]) -> Dict[str, Any]:
    from api.deps import get_runtime_pipeline
    from src.factories import TenantAwareFactory
    from scripts.build_kg import build

    cfg = _runtime()
    meta = dict(job.get("meta") or {})
    owner_id = str(meta.get("owner_id") or meta.get("user_id") or "")
    raw_dir = str(meta.get("dir") or "")
    collection_name = str(meta.get("collection_name") or "")
    kb_id = str(meta.get("kb_id") or "")
    if not owner_id or (not raw_dir and not collection_name):
        raise ValueError("知识图谱任务缺少 owner_id 或数据源")
    pipeline = get_runtime_pipeline(user_id=owner_id)
    pipeline.ensure_llm()
    report(0.05, "extract")
    kg_store = TenantAwareFactory.get_kg_store(owner_id, cfg)
    if collection_name:
        from scripts.build_kg import build_from_collection

        summary = build_from_collection(
            collection_name,
            llm=pipeline.llm,
            store=kg_store,
            kb_id=kb_id,
        )
    else:
        summary = build(
            input_dir=raw_dir,
            llm=pipeline.llm,
            store=kg_store,
        )
    report(1.0, "done")
    return summary


_EXECUTORS = {
    "file": _ingest_file,
    "url": _ingest_url,
    "dir": _ingest_dir,
    "kg_build": _build_kg,
}


def execute_job(job: Dict[str, Any]) -> Dict[str, Any]:
    """Execute one claimed job and persist its terminal state."""
    job_id = str(job.get("job_id") or "")
    kind = str(job.get("kind") or "")
    runner = _EXECUTORS.get(kind)
    if not job_id or runner is None:
        raise ValueError(f"不支持的入库任务类型: {kind}")
    report = _reporter(job_id)
    update_job(job_id, status="running", stage="started", progress=0.02, owner=WORKER_ID)
    try:
        result = runner(job, report)
        update_job(
            job_id,
            status="done",
            stage="done",
            progress=1.0,
            result=result,
            error=None,
            owner=WORKER_ID,
        )
        logger.info("隔离入库任务完成 job_id=%s kind=%s", job_id, kind)
        return result
    except Exception as exc:
        blob_id = str((job.get("meta") or {}).get("blob_id") or "")
        if blob_id:
            try:
                from src.raw_storage import discard_pending_blob

                discard_pending_blob(blob_id)
            except Exception:
                pass
        logger.exception("隔离入库任务失败 job_id=%s kind=%s", job_id, kind)
        update_job(
            job_id,
            status="failed",
            stage="failed",
            error=f"{type(exc).__name__}: {str(exc)[:1800]}",
            owner=WORKER_ID,
        )
        raise


def _validate_worker_runtime() -> None:
    """Fail fast when a worker starts with an incomplete HA configuration."""
    from src.runtime_profile import validate_runtime_profile
    from src.utils import apply_env_overrides, load_config

    cfg = apply_env_overrides(load_config("config/config.yaml"))
    validate_runtime_profile(cfg)


def _run_once_impl() -> bool:
    _ensure_job_database()
    job = claim_next_job(WORKER_ID)
    if job is None:
        return False
    execute_job(job)
    return True


def _start_lease_heartbeat() -> tuple[threading.Event, threading.Thread]:
    stop_heartbeat = threading.Event()

    def _heartbeat() -> None:
        while not stop_heartbeat.wait(10.0):
            try:
                write_worker_heartbeat(WORKER_ID)
            except Exception:
                logger.warning("入库 worker 心跳写入失败", exc_info=True)

    write_worker_heartbeat(WORKER_ID)
    heartbeat_thread = threading.Thread(
        target=_heartbeat,
        name="ingest-worker-heartbeat",
        daemon=True,
    )
    heartbeat_thread.start()
    return stop_heartbeat, heartbeat_thread


def _finish_lease_heartbeat(
    stop_heartbeat: threading.Event,
    heartbeat_thread: threading.Thread,
    *,
    reason: str,
) -> int:
    stop_heartbeat.set()
    heartbeat_thread.join(timeout=5.0)
    interrupted = 0
    try:
        interrupted = interrupt_owner(WORKER_ID, reason)
    except Exception as exc:  # noqa: BLE001
        logger.warning("入库 worker 关闭状态写入失败: %s", exc)
    if not heartbeat_thread.is_alive():
        try:
            remove_worker_heartbeat(WORKER_ID)
        except Exception as exc:  # noqa: BLE001
            logger.warning("入库 worker 心跳清理失败: %s", exc)
    else:
        logger.warning("入库 worker 心跳线程未在 5 秒内退出")
    return int(interrupted)


def run_once() -> bool:
    if execution_mode() != "worker":
        raise RuntimeError("INGEST_EXECUTION_MODE 必须设为 worker 才能启动隔离入库进程")
    _validate_worker_runtime()
    _ensure_job_database()
    stop_heartbeat, heartbeat_thread = _start_lease_heartbeat()
    try:
        return _run_once_impl()
    finally:
        _finish_lease_heartbeat(
            stop_heartbeat,
            heartbeat_thread,
            reason="worker 单次执行中断，任务未完成；请重新提交",
        )


def _install_stop_handlers(stop_event: threading.Event) -> Callable[[], None]:
    """Turn SIGTERM/SIGINT into one graceful worker shutdown request."""
    if threading.current_thread() is not threading.main_thread():
        return lambda: None

    previous: Dict[int, Any] = {}

    def _request_stop(_signum: int, _frame: Any) -> None:
        stop_event.set()

    for name in ("SIGTERM", "SIGINT"):
        signum = getattr(signal, name, None)
        if signum is None:
            continue
        try:
            previous[signum] = signal.getsignal(signum)
            signal.signal(signum, _request_stop)
        except (OSError, ValueError):
            continue

    def _restore() -> None:
        for signum, handler in previous.items():
            try:
                signal.signal(signum, handler)
            except (OSError, ValueError):
                continue

    return _restore


def run_forever(
    poll_seconds: float = 2.0,
    *,
    stop_event: Optional[threading.Event] = None,
) -> None:
    _validate_worker_runtime()
    logger.info("隔离入库 worker 启动 id=%s", WORKER_ID)
    _ensure_job_database()
    stop_event = stop_event or threading.Event()
    stop_heartbeat, heartbeat_thread = _start_lease_heartbeat()
    restore_handlers = _install_stop_handlers(stop_event)
    interrupted = 0
    try:
        while not stop_event.is_set():
            try:
                if not _run_once_impl():
                    stop_event.wait(max(0.2, float(poll_seconds)))
            except KeyboardInterrupt:
                stop_event.set()
            except Exception:
                logger.exception("隔离入库 worker 本轮失败，稍后继续")
                stop_event.wait(max(1.0, float(poll_seconds)))
    finally:
        restore_handlers()
        interrupted = _finish_lease_heartbeat(
            stop_heartbeat,
            heartbeat_thread,
            reason="worker 正在滚动重启，任务中断；请重新提交",
        )
        logger.info(
            "隔离入库 worker 已停止 id=%s interrupted_jobs=%s",
            WORKER_ID,
            interrupted,
        )


__all__ = ["WORKER_ID", "execute_job", "run_forever", "run_once"]
