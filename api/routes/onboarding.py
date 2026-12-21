"""首次体验：可重复载入的可信问答示例库。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from api.deps import get_runtime_config, get_splitter
from src.data_quality import run_data_pipeline
from src.db.database import get_db
from src.db.models import DocumentRecord, KnowledgeBase, User
from src.demo_corpus import DEMO_DOCS
from src.document_loader import Document
from src.factories import TenantAwareFactory
from src.kb_service import KBError, create_kb, list_accessible_kbs
from src.middleware.identity import get_current_user
from src.team_auth import require_editor
from src.utils import ensure_dir, get_logger, resolve_path

logger = get_logger("api.routes.onboarding")
router = APIRouter()

DEMO_KB_NAME = "可信问答示例"
DEMO_DESCRIPTION = "用四篇短资料体验最新版制度、证据引用与无依据拒答"

DEMO_EXAMPLES = (
    {
        "label": "制度与流程",
        "title": "查清具体标准和时限",
        "question": "2026 版制度下，一线城市住宿标准和报销时限分别是什么？",
        "hint": "定位到制度条款并附原文",
    },
    {
        "label": "合同与审批",
        "title": "确认多级审批责任",
        "question": "超过 50 万元的合同需要哪些角色审批？",
        "hint": "汇总审批角色并标注依据",
    },
    {
        "label": "产品与安全",
        "title": "看懂系统如何保证可信",
        "question": "知阁如何让回答可追溯？",
        "hint": "从产品机制资料中提取答案",
    },
)
SAMPLE_QUESTIONS = tuple(item["question"] for item in DEMO_EXAMPLES)
REFUSAL_QUESTION = "公司年会的抽奖一等奖是什么？"
REFUSAL_EXAMPLE = {
    "label": "可信边界",
    "title": "没有资料时明确拒答",
    "question": REFUSAL_QUESTION,
    "hint": "验证系统不会编造答案",
    "tone": "boundary",
}


def _demo_kb(db: Session, user: User) -> KnowledgeBase | None:
    return (
        db.query(KnowledgeBase)
        .filter(
            KnowledgeBase.user_id == user.id,
            KnowledgeBase.name == DEMO_KB_NAME,
        )
        .first()
    )


def _demo_status(db: Session, user: User) -> Dict[str, Any]:
    demo = _demo_kb(db, user)
    demo_docs = 0
    demo_chunks = 0
    if demo is not None:
        rows = (
            db.query(DocumentRecord)
            .filter(
                DocumentRecord.user_id == user.id,
                DocumentRecord.kb_id == demo.id,
                DocumentRecord.index_status == "indexed",
            )
            .all()
        )
        demo_docs = len(rows)
        demo_chunks = sum(int(row.chunk_count or 0) for row in rows)

    accessible = list_accessible_kbs(db, user)
    total_docs = sum(int(kb.doc_count or 0) for kb, _ in accessible)
    return {
        "ready": demo_docs >= len(DEMO_DOCS),
        "first_run": total_docs == 0,
        "demo_kb_id": demo.id if demo is not None else None,
        "demo_documents": demo_docs,
        "demo_chunks": demo_chunks,
        "steps": [
            {"id": "demo", "title": "载入示例知识库", "done": demo_docs > 0},
            {"id": "answer", "title": "提一个可引用的问题", "done": False},
            {"id": "refusal", "title": "验证无依据拒答", "done": False},
        ],
        "sample_questions": list(SAMPLE_QUESTIONS),
        "examples": [*DEMO_EXAMPLES, REFUSAL_EXAMPLE],
        "refusal_question": REFUSAL_QUESTION,
        "refusal_example": REFUSAL_EXAMPLE,
    }


@router.get("/api/v1/onboarding", tags=["首次体验"])
def onboarding_status(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    return _demo_status(db, current_user)


@router.post("/api/v1/onboarding/demo", tags=["首次体验"])
async def create_demo(
    current_user: User = Depends(require_editor),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """创建或刷新示例库；所有写入使用固定来源，重复调用不会产生重复文档。"""
    cfg = get_runtime_config()
    kb = _demo_kb(db, current_user)
    if kb is None:
        try:
            kb = create_kb(db, current_user, DEMO_KB_NAME, DEMO_DESCRIPTION, cfg)
        except KBError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    from src.raw_storage import raw_storage_backend, store_pending_blob

    shared_raw = raw_storage_backend(cfg) == "postgres"
    raw_dir = resolve_path(cfg.get("paths", {}).get("raw_docs", "data/raw")) / current_user.id[:8]
    if not shared_raw:
        ensure_dir(raw_dir)
    docs = []
    for item in DEMO_DOCS:
        path = raw_dir / item["filename"]
        if not shared_raw:
            path.write_text(item["content"], encoding="utf-8")
        docs.append(
            Document(
                page=1,
                content=item["content"],
                metadata={
                    "source": item["filename"],
                    "filepath": str(path) if not shared_raw else item["filename"],
                    "title": item["title"],
                    "ext": ".md",
                    "doc_status": "active",
                    "acl": current_user.department or cfg.get("data_quality", {}).get("default_acl", "*"),
                    "department": current_user.department or "",
                    "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "kb_id": kb.id,
                },
            )
        )

    chunks, report = await run_in_threadpool(
        run_data_pipeline,
        docs,
        cfg,
        get_splitter(cfg),
        None,
    )
    if not chunks:
        raise HTTPException(
            status_code=422,
            detail=f"示例资料未通过当前数据准入门：{report.get('gate', {})}",
        )
    for chunk in chunks:
        chunk.metadata["kb_id"] = kb.id

    store = TenantAwareFactory.get_chroma_store_by_name(kb.collection_name, cfg)

    from api.routes.chat_ingest import _commit_ingestion_metadata
    from src.ingest_transaction import replace_chunks_with_callback

    demo_sources = [str(item["filename"]) for item in DEMO_DOCS]

    def _write() -> int:
        def _metadata_writer(tx_db) -> None:
            if shared_raw and tx_db is not None:
                chunk_sources = {
                    str(chunk.metadata.get("source") or "") for chunk in chunks
                }
                report["raw_blob_ids"] = {
                    str(item["filename"]): store_pending_blob(
                        tx_db,
                        user_id=current_user.id,
                        kb_id=kb.id,
                        source=str(item["filename"]),
                        original_name=str(item["filename"]),
                        content=str(item["content"]).encode("utf-8"),
                        content_type="text/markdown; charset=utf-8",
                    )
                    for item in DEMO_DOCS
                    if str(item["filename"]) in chunk_sources
                }
            _commit_ingestion_metadata(
                current_user.id,
                chunks,
                report,
                kb.id,
                db=tx_db,
                strict_versions=True,
            )

        return replace_chunks_with_callback(
            store,
            chunks,
            demo_sources,
            metadata_writer=_metadata_writer,
        )

    inserted = await run_in_threadpool(_write)
    try:
        from api.deps import invalidate_runtime_cache_without_loading

        await run_in_threadpool(
            invalidate_runtime_cache_without_loading,
            {
                "id": kb.id,
                "name": kb.name,
                "collection_name": kb.collection_name,
                "owner_id": kb.user_id,
            },
        )
    except Exception:
        logger.debug("示例库缓存失效失败", exc_info=True)

    status = _demo_status(db, current_user)
    return {
        **status,
        "ready": True,
        "ingested": int(inserted),
        "documents": len(DEMO_DOCS),
        "chunks": len(chunks),
        "kb": {
            "id": kb.id,
            "name": kb.name,
            "collection_name": kb.collection_name,
        },
    }
