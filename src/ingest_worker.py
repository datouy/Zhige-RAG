"""Isolated durable ingestion worker.

The API persists jobs and never parses, OCRs, embeds or writes vectors when
``INGEST_EXECUTION_MODE=worker``. A separately managed process claims jobs
under the shared file lock, so a large PDF cannot starve health checks or
request handling in the API workers.
"""
from __future__ import annotations

import os
import socket
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from src.ingest_jobs import (
    claim_next_job,
    execution_mode,
    fail_job,
    touch_job,
    update_job,
    write_worker_heartbeat,
)
from src.utils import get_logger

logger = get_logger("ingest_worker")

WORKER_ID = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


class LeaseLostError(RuntimeError):
    """The durable job belongs to another worker or has reached a terminal state."""


def _reporter(
    job_id: str, lease_lost: Optional[threading.Event] = None
) -> Callable[[float, str], None]:
    def report(progress: float, stage: str) -> None:
        if lease_lost is not None and lease_lost.is_set():
            raise LeaseLostError("任务租约已失效，停止阶段更新")
        updated = update_job(
            job_id,
            expected_owner=WORKER_ID,
            status="running",
            progress=max(0.0, min(1.0, float(progress))),
            stage=str(stage),
            owner=WORKER_ID,
        )
        if not updated:
            if lease_lost is not None:
                lease_lost.set()
            raise LeaseLostError("任务租约已失效，停止阶段更新")

    return report


def _save_checkpoint(
    job: Dict[str, Any],
    checkpoint: Dict[str, Any],
    *,
    progress: float,
    stage: str,
) -> None:
    """Persist a phase boundary before doing any dependent work."""
    updated = update_job(
        str(job["job_id"]),
        expected_owner=WORKER_ID,
        status="running",
        progress=max(0.0, min(1.0, float(progress))),
        stage=str(stage),
        checkpoint=checkpoint,
        owner=WORKER_ID,
    )
    if not updated:
        raise LeaseLostError("任务租约已失效，checkpoint 未写入")
    job["checkpoint"] = checkpoint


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
        _replace_changed_sources,
    )
    from api.deps import get_splitter
    from src.data_quality import run_data_pipeline
    from src.acl import apply_acl_template
    from src.document_loader import load_document
    from src.document_meta import enrich_file
    from src.ingest_checkpoint import (
        build_checkpoint,
        checkpoint_chunks,
        load_checkpoint,
    )
    from src.raw_storage import build_raw_storage

    cfg = _runtime()
    kb, store = _store_for(job, cfg)
    meta = dict(job.get("meta") or {})
    acl_policy = meta.get("acl_template") if isinstance(meta.get("acl_template"), dict) else None
    storage_key = str(meta.get("storage_key") or "")
    checkpoint = load_checkpoint(job)
    # Once parsing is checkpointed, the immutable source object is no longer on
    # the critical path for retry. This also allows cleanup/retention to remove
    # it between attempts without causing a second OCR pass.
    storage = build_raw_storage(cfg) if storage_key and not checkpoint else None
    materialized = storage.materialize(storage_key) if storage is not None else None
    path = materialized.path if materialized is not None else Path(str(meta.get("path") or ""))
    source_name = str(meta.get("source_name") or meta.get("original_name") or path.name)
    try:
        if checkpoint:
            chunks = checkpoint_chunks(checkpoint)
            data_report = dict(checkpoint.get("data_report") or {})
            docs_count = int(checkpoint.get("docs") or 0)
        else:
            if not path.is_file():
                raise FileNotFoundError("待入库文件不存在或已被清理")
            report(0.1, "parse")
            loader = cfg.get("document_loader") or {}
            ocr_cfg = loader.get("ocr") or {}
            xiaomi_cfg = loader.get("xiaomi") or {}
            vision_cfg = loader.get("vision") or {}
            docs = enrich_file(
                path,
                fallback_title=Path(source_name).stem,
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
                    path,
                    pdf_engine=loader.get("pdf_engine", "pdfplumber"),
                    encoding=loader.get("encoding", "utf-8"),
                    ocr_cfg=ocr_cfg,
                    xiaomi_cfg=xiaomi_cfg,
                    vision_cfg=vision_cfg,
                )
            for doc in docs:
                doc.metadata = dict(doc.metadata or {})
                doc.metadata["source"] = source_name
                doc.metadata["filepath"] = (
                    f"raw://{storage_key}" if storage_key else str(path)
                )
            if acl_policy:
                apply_acl_template(docs, acl_policy)
            report(0.35, "chunk")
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
                raise RuntimeError(
                    f"文件解析后没有可用内容: {data_report.get('gate', {})}"
                )
            for chunk in chunks:
                chunk.metadata["kb_id"] = kb["id"]
            docs_count = len(docs)
            checkpoint = build_checkpoint(
                stage="chunked",
                chunks=chunks,
                data_report=data_report,
                docs=docs_count,
            )
            _save_checkpoint(job, checkpoint, progress=0.5, stage="checkpointed")

        if str(checkpoint.get("stage") or "") != "upserted":
            report(0.55, "upsert")
            inserted, incremental = _replace_changed_sources(
                store=store,
                user_id=kb["owner_id"],
                kb_id=kb["id"],
                chunks=chunks,
                report=data_report,
            )
            result = {
                "filename": source_name,
                "docs": docs_count,
                "chunks": len(chunks),
                "ingested": inserted,
                "changed": incremental["changed"],
                "unchanged": incremental["unchanged"],
                "kb_id": kb["id"],
                "data_quality": data_report,
            }
            checkpoint = build_checkpoint(
                stage="upserted",
                chunks=chunks,
                data_report=data_report,
                docs=docs_count,
                result=result,
            )
            _save_checkpoint(job, checkpoint, progress=0.9, stage="checkpointed")
        else:
            result = dict(checkpoint.get("result") or {})
            result.setdefault("filename", source_name)
            result.setdefault("docs", docs_count)
            result.setdefault("chunks", len(chunks))
            result.setdefault("kb_id", kb["id"])
            result.setdefault("data_quality", data_report)
        report(0.95, "invalidate")
        try:
            from api.deps import get_runtime_pipeline

            get_runtime_pipeline(user_id=kb["owner_id"], kb=kb).invalidate_answer_cache()
        except Exception:
            logger.debug("worker cache invalidation failed", exc_info=True)
        _maybe_trigger_kg_build(kb["owner_id"], cfg)
        return result
    finally:
        if storage is not None and materialized is not None:
            storage.cleanup(materialized)


def _ingest_url(job: Dict[str, Any], report: Callable[[float, str], None]) -> Dict[str, Any]:
    from api.routes.chat import (
        _ingest_guard_provider,
        _maybe_trigger_kg_build,
        _replace_changed_sources,
    )
    from api.deps import get_splitter
    from src.data_quality import run_data_pipeline
    from src.document_loader import Document
    from src.web_search import fetch_page_for_ingest
    from src.acl import apply_acl_template
    from src.ingest_checkpoint import build_checkpoint, checkpoint_chunks, load_checkpoint

    cfg = _runtime()
    kb, store = _store_for(job, cfg)
    meta = dict(job.get("meta") or {})
    acl_policy = meta.get("acl_template") if isinstance(meta.get("acl_template"), dict) else None
    url = str(meta.get("url") or "")
    if not url:
        raise ValueError("网页任务缺少 URL")
    url_cfg = (cfg.get("document_loader") or {}).get("url") or {}
    checkpoint = load_checkpoint(job)
    if checkpoint:
        chunks = checkpoint_chunks(checkpoint)
        data_report = dict(checkpoint.get("data_report") or {})
        result = dict(checkpoint.get("result") or {})
        page = None
        title = str(result.get("title") or meta.get("title") or url)
        source = str(result.get("final_url") or result.get("url") or url)
    else:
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
        result = {
            "url": page["url"],
            "final_url": source,
            "title": title,
            "chars": int(page["chars"]),
            "extractor": page.get("extractor", "builtin"),
            "docs": 1,
            "chunks": len(chunks),
            "kb_id": kb["id"],
        }
        checkpoint = build_checkpoint(
            stage="chunked",
            chunks=chunks,
            data_report=data_report,
            docs=1,
            result=result,
        )
        _save_checkpoint(job, checkpoint, progress=0.55, stage="checkpointed")
    if str(checkpoint.get("stage") or "") != "upserted":
        report(0.7, "upsert")
        inserted, incremental = _replace_changed_sources(
            store=store,
            user_id=kb["owner_id"],
            kb_id=kb["id"],
            chunks=chunks,
            report=data_report,
        )
        result.update(
            ingested=inserted,
            changed=incremental["changed"],
            unchanged=incremental["unchanged"],
        )
        checkpoint = build_checkpoint(
            stage="upserted",
            chunks=chunks,
            data_report=data_report,
            docs=1,
            result=result,
        )
        _save_checkpoint(job, checkpoint, progress=0.9, stage="checkpointed")
    try:
        from api.deps import get_runtime_pipeline

        get_runtime_pipeline(user_id=kb["owner_id"], kb=kb).invalidate_answer_cache()
    except Exception:
        logger.debug("worker cache invalidation failed", exc_info=True)
    _maybe_trigger_kg_build(kb["owner_id"], cfg)
    return result


def _ingest_dir(job: Dict[str, Any], report: Callable[[float, str], None]) -> Dict[str, Any]:
    from api.routes.chat import (
        _ingest_guard_provider,
        _maybe_trigger_kg_build,
        _replace_changed_sources,
    )
    from api.deps import get_splitter
    from src.data_quality import run_data_pipeline
    from src.document_loader import load_directory
    from src.document_meta import enrich_directory
    from src.acl import apply_acl_template
    from src.ingest_checkpoint import build_checkpoint, checkpoint_chunks, load_checkpoint

    cfg = _runtime()
    kb, store = _store_for(job, cfg)
    meta = dict(job.get("meta") or {})
    acl_policy = meta.get("acl_template") if isinstance(meta.get("acl_template"), dict) else None
    target = Path(str(meta.get("dir") or ""))
    loader = cfg.get("document_loader") or {}
    checkpoint = load_checkpoint(job)
    if checkpoint:
        chunks = checkpoint_chunks(checkpoint)
        data_report = dict(checkpoint.get("data_report") or {})
        docs_count = int(checkpoint.get("docs") or 0)
        result = dict(checkpoint.get("result") or {})
    else:
        if not target.is_dir():
            raise FileNotFoundError("批量入库目录不存在")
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
        report(0.4, "chunk")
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
        docs_count = len(docs)
        result = {
            "dir": str(target),
            "docs": docs_count,
            "chunks": len(chunks),
            "kb_id": kb["id"],
            "data_quality": data_report,
        }
        checkpoint = build_checkpoint(
            stage="chunked",
            chunks=chunks,
            data_report=data_report,
            docs=docs_count,
            result=result,
        )
        _save_checkpoint(job, checkpoint, progress=0.55, stage="checkpointed")
    if str(checkpoint.get("stage") or "") != "upserted":
        report(0.6, "upsert")
        inserted, incremental = _replace_changed_sources(
            store=store,
            user_id=kb["owner_id"],
            kb_id=kb["id"],
            chunks=chunks,
            report=data_report,
        )
        result.update(
            ingested=inserted,
            changed=incremental["changed"],
            unchanged=incremental["unchanged"],
        )
        checkpoint = build_checkpoint(
            stage="upserted",
            chunks=chunks,
            data_report=data_report,
            docs=docs_count,
            result=result,
        )
        _save_checkpoint(job, checkpoint, progress=0.9, stage="checkpointed")
    try:
        from api.deps import get_runtime_pipeline

        get_runtime_pipeline(user_id=kb["owner_id"], kb=kb).invalidate_answer_cache()
    except Exception:
        logger.debug("worker cache invalidation failed", exc_info=True)
    _maybe_trigger_kg_build(kb["owner_id"], cfg)
    return result


def _build_kg(job: Dict[str, Any], report: Callable[[float, str], None]) -> Dict[str, Any]:
    from api.deps import get_runtime_pipeline
    from src.factories import TenantAwareFactory
    from scripts.build_kg import build

    cfg = _runtime()
    meta = dict(job.get("meta") or {})
    owner_id = str(meta.get("owner_id") or meta.get("user_id") or "")
    raw_dir = str(meta.get("dir") or "")
    if not owner_id or not raw_dir:
        raise ValueError("知识图谱任务缺少 owner_id 或目录")
    pipeline = get_runtime_pipeline(user_id=owner_id)
    pipeline.ensure_llm()
    report(0.05, "extract")
    summary = build(
        input_dir=raw_dir,
        llm=pipeline.llm,
        store=TenantAwareFactory.get_kg_store(owner_id, cfg),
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
    lease_lost = threading.Event()
    report = _reporter(job_id, lease_lost)
    if not update_job(
        job_id,
        expected_owner=WORKER_ID,
        status="running",
        stage="started",
        progress=0.02,
        owner=WORKER_ID,
    ):
        raise RuntimeError("任务租约已失效，拒绝执行")
    stop_lease = threading.Event()
    lease_seconds = max(
        5.0,
        min(
            300.0,
            float(os.getenv("INGEST_JOB_LEASE_HEARTBEAT_SECONDS", "30") or 30),
        ),
    )

    def _renew_lease() -> None:
        while not stop_lease.wait(lease_seconds):
            try:
                if not touch_job(job_id, WORKER_ID):
                    lease_lost.set()
                    logger.warning("入库任务租约续期被拒绝 job_id=%s", job_id)
                    return
            except Exception:
                lease_lost.set()
                logger.warning("入库任务租约续期失败 job_id=%s", job_id, exc_info=True)
                return

    lease_thread = threading.Thread(
        target=_renew_lease,
        name=f"ingest-lease-{job_id}",
        daemon=True,
    )
    lease_thread.start()
    try:
        if lease_lost.is_set():
            raise LeaseLostError("任务租约已失效，拒绝执行")
        result = runner(job, report)
        if not update_job(
            job_id,
            expected_owner=WORKER_ID,
            status="done",
            stage="done",
            progress=1.0,
            result=result,
            error=None,
            owner=WORKER_ID,
        ):
            raise RuntimeError("任务租约已失效，结果未写入")
        logger.info("隔离入库任务完成 job_id=%s kind=%s", job_id, kind)
        return result
    except Exception as exc:
        logger.exception("隔离入库任务失败 job_id=%s kind=%s", job_id, kind)
        # Bad task input will never heal by retrying. Network, database and
        # model failures are treated as transient and enter the retry/DLQ path.
        retryable = not isinstance(
            exc, (ValueError, FileNotFoundError, KeyError, LeaseLostError)
        )
        fail_job(
            job_id,
            f"{type(exc).__name__}: {str(exc)[:1800]}",
            retryable=retryable,
            expected_owner=WORKER_ID,
        )
        raise
    finally:
        stop_lease.set()
        lease_thread.join(timeout=1.0)


def run_once() -> bool:
    if execution_mode() != "worker":
        raise RuntimeError("INGEST_EXECUTION_MODE 必须设为 worker 才能启动隔离入库进程")
    job = claim_next_job(WORKER_ID)
    if job is None:
        return False
    execute_job(job)
    return True


def run_forever(poll_seconds: float = 2.0) -> None:
    logger.info("隔离入库 worker 启动 id=%s", WORKER_ID)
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
    while True:
        try:
            if not run_once():
                time.sleep(max(0.2, float(poll_seconds)))
        except KeyboardInterrupt:
            stop_heartbeat.set()
            logger.info("隔离入库 worker 收到停止信号")
            return
        except Exception:
            logger.exception("隔离入库 worker 本轮失败，稍后继续")
            time.sleep(max(1.0, float(poll_seconds)))


__all__ = ["WORKER_ID", "execute_job", "run_forever", "run_once"]
