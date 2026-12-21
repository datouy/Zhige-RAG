#!/usr/bin/env python
"""Create the deterministic knowledge base used by local and CI evaluation."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from api.deps import get_splitter
from src.data_quality import run_data_pipeline
from src.db.database import SessionLocal, init_db
from src.db.models import KnowledgeBase
from src.demo_corpus import EVAL_CORPUS, EVAL_KB_NAME
from src.document_loader import Document
from src.factories import TenantAwareFactory
from src.kb_service import create_kb
from src.middleware.identity import get_local_user
from src.utils import apply_env_overrides, ensure_dir, load_config, resolve_path


def seed_eval_corpus(config_path: str = "config/config.yaml") -> Dict[str, Any]:
    """Create or refresh a dedicated KB whose sources match the eval dataset."""
    init_db()
    cfg = apply_env_overrides(load_config(str(resolve_path(config_path))))
    db = SessionLocal()
    try:
        user = get_local_user(db)
        kb = (
            db.query(KnowledgeBase)
            .filter(
                KnowledgeBase.user_id == user.id,
                KnowledgeBase.name == EVAL_KB_NAME,
            )
            .first()
        )
        if kb is None:
            kb = create_kb(db, user, EVAL_KB_NAME, "CI 与本地回归使用的固定语料", cfg)

        raw_root = resolve_path(cfg["paths"]["raw_docs"]) / user.id[:8] / "eval_fixtures"
        ensure_dir(raw_root)
        docs = []
        for item in EVAL_CORPUS:
            filename = str(item["filename"])
            path = raw_root / filename
            path.write_text(str(item["content"]), encoding="utf-8")
            docs.append(
                Document(
                    page=1,
                    content=str(item["content"]),
                    metadata={
                        "source": filename,
                        "filepath": str(path),
                        "title": str(item["title"]),
                        "ext": path.suffix.lower(),
                        "doc_status": "active",
                        "acl": "*",
                        "department": "",
                        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "kb_id": kb.id,
                    },
                )
            )

        chunks, report = run_data_pipeline(docs, cfg, get_splitter(cfg))
        if not chunks:
            raise RuntimeError(f"评测语料未通过数据准入门：{report.get('gate', {})}")
        for chunk in chunks:
            chunk.metadata["kb_id"] = kb.id

        sources = [str(item["filename"]) for item in EVAL_CORPUS]
        store = TenantAwareFactory.get_chroma_store_by_name(kb.collection_name, cfg)

        from api.routes.chat_ingest import _commit_ingestion_metadata
        from src.ingest_transaction import replace_chunks_with_callback

        inserted = replace_chunks_with_callback(
            store,
            chunks,
            sources,
            metadata_writer=lambda tx_db: _commit_ingestion_metadata(
                user.id, chunks, report, kb.id, db=tx_db, strict_versions=True
            ),
        )
        return {
            "kb_id": kb.id,
            "kb_name": kb.name,
            "collection": kb.collection_name,
            "documents": len(docs),
            "chunks": len(chunks),
            "inserted": inserted,
        }
    finally:
        db.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="创建固定评测语料库")
    parser.add_argument("--config", default="config/config.yaml")
    parser.add_argument("--json", action="store_true", help="仅输出 JSON 摘要")
    args = parser.parse_args()
    summary = seed_eval_corpus(args.config)
    if args.json:
        print(json.dumps(summary, ensure_ascii=False))
    else:
        print(
            "评测语料已就绪："
            f"{summary['kb_name']} / {summary['collection']} / "
            f"{summary['documents']} 文档 / {summary['chunks']} 分块"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
