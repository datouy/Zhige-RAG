"""Build knowledge graph from raw documents.

Usage:
    python -m scripts.build_kg --input data/raw --output data/kg.db --limit 5

This script reads documents from a directory, splits them into chunks,
extracts entities/relations using KGExtractor, and stores them into KGStore.
The LLM is optional; if not provided, only lexical fallback triples are added.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Dict, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.document_loader import load_directory  # noqa: E402
from src.kg import KGExtractor, create_kg_store, persist_graph  # noqa: E402
from src.llm import LocalLLM  # noqa: E402
from src.text_splitter import ChineseTextSplitter, RecursiveTextSplitter  # noqa: E402
from src.utils import get_logger, load_config, resolve_path  # noqa: E402

logger = get_logger("build_kg")


def _extract_and_store(
    chunks: list[dict],
    *,
    llm,
    store,
    kg_cfg: dict,
    documents: int,
) -> Dict:
    """Run optional LLM extraction over prepared chunks and persist the graph."""
    extractor = None
    if llm is not None:
        extractor_cfg = kg_cfg.get("extractor", {}) or {}
        extractor = KGExtractor(
            llm=llm,
            max_entities_per_chunk=int(extractor_cfg.get("max_entities_per_chunk", 20)),
            max_relations_per_chunk=int(extractor_cfg.get("max_relations_per_chunk", 30)),
        )

    entities, relations, triples = [], [], []
    if extractor is not None and chunks:
        entities, relations, triples = extractor.extract_from_chunks(chunks)
    if entities or relations:
        persist_graph(store, entities, relations)

    counts = store.count()
    return {
        "entities": counts["entities"],
        "relations": counts["relations"],
        "triples": len(triples),
        "documents": int(documents),
        "chunks": len(chunks),
    }


def _normalize_metadata(raw) -> dict:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", errors="ignore")
    if isinstance(raw, str) and raw.strip():
        try:
            value = json.loads(raw)
        except (TypeError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}
    return {}


def build_from_collection(
    collection_name: str,
    *,
    llm=None,
    store=None,
    config_path: str = "config/config.yaml",
    kb_id: str = "",
    limit: Optional[int] = None,
) -> Dict:
    """Build the graph from chunks already stored in shared PostgreSQL/SQLite.

    Shared raw-document mode has no per-user directory on API/worker pods.
    Reading ``rag_chunks`` keeps graph extraction usable with multiple
    replicas and without a PVC. Draft/expired documents are skipped by the
    same ``doc_status`` rule used by retrieval.
    """
    from sqlalchemy import text

    from src.db.database import SessionLocal

    cfg = load_config(config_path)
    kg_cfg = cfg.get("knowledge_graph", {}) or {}
    collection = str(collection_name or "").strip()
    if not collection:
        raise ValueError("collection_name 不能为空")
    if store is None:
        raise ValueError("build_from_collection 需要显式传入隔离的图谱 store")

    db = SessionLocal()
    try:
        rows = db.execute(
            text(
                "SELECT id, text, source, metadata FROM rag_chunks "
                "WHERE collection_name = :c ORDER BY source ASC, chunk_index ASC"
            ),
            {"c": collection},
        ).fetchall()
    finally:
        db.close()

    chunks: list[dict] = []
    sources: set[str] = set()
    for row in rows:
        metadata = _normalize_metadata(row[3])
        status = str(metadata.get("doc_status") or "active").strip().lower()
        if status != "active":
            continue
        row_kb = str(metadata.get("kb_id") or "")
        if kb_id and row_kb and row_kb != str(kb_id):
            continue
        source = str(row[2] or metadata.get("source") or "")
        if not source:
            continue
        chunks.append(
            {
                "text": str(row[1] or ""),
                "source_doc": source,
                "chunk_id": str(row[0]),
                "metadata": metadata,
            }
        )
        sources.add(source)
        if limit is not None and int(limit) > 0 and len(chunks) >= int(limit):
            break
    if not chunks:
        logger.info("共享向量表中没有可构建图谱的 active 分块: %s", collection)
        counts = store.count()
        return {
            "entities": counts["entities"],
            "relations": counts["relations"],
            "triples": 0,
            "documents": 0,
            "chunks": 0,
        }
    return _extract_and_store(
        chunks,
        llm=llm,
        store=store,
        kg_cfg=kg_cfg,
        documents=len(sources),
    )


def get_splitter(cfg: dict):
    sp = cfg.get("text_splitter", {}) or {}
    strategy = sp.get("strategy", "chinese")
    if strategy == "chinese":
        return ChineseTextSplitter(
            chunk_size=sp.get("chunk_size", 300),
            chunk_overlap=sp.get("chunk_overlap", 50),
            separators=sp.get("chinese_separators") or sp.get("separators"),
            keep_separator=sp.get("keep_separator", True),
            min_chunk_size=sp.get("min_chunk_size", 32),
        )
    return RecursiveTextSplitter(
        chunk_size=sp.get("chunk_size", 512),
        chunk_overlap=sp.get("chunk_overlap", 64),
    )


def build(
    input_dir: str,
    output_path: Optional[str] = None,
    backend: Optional[str] = None,
    limit: Optional[int] = None,
    llm: Optional[LocalLLM] = None,
    config_path: str = "config/config.yaml",
    store=None,
) -> Dict:
    """构建知识图谱。

    Args:
        store: 已构造好的 KGStore（多租户场景由路由传入用户专属 store）。
            传入时忽略 output_path/backend，**不会**再按配置创建全局库——
            之前 API 路由虽然构造了租户 pipeline，但抽取结果全部写进了
            全局 data/kg.db，租户隔离被破坏。
    """
    cfg = load_config(config_path)
    kg_cfg = cfg.get("knowledge_graph", {}) or {}

    target = resolve_path(input_dir)
    if not target.exists():
        raise FileNotFoundError(f"输入目录不存在: {input_dir}")

    docs = load_directory(
        target,
        pdf_engine=cfg["document_loader"].get("pdf_engine", "pdfplumber"),
        recursive=True,
        ocr_cfg=cfg.get("document_loader", {}).get("ocr") or {},
        xiaomi_cfg=cfg.get("document_loader", {}).get("xiaomi") or {},
        vision_cfg=cfg.get("document_loader", {}).get("vision") or {},
        encoding=cfg["document_loader"].get("encoding", "utf-8"),
    )
    if limit is not None and limit > 0:
        docs = docs[:limit]
    if not docs:
        logger.warning("目录中没有可处理的文档: %s", input_dir)
        return {"entities": 0, "relations": 0, "documents": 0, "triples": 0}

    splitter = get_splitter(cfg)
    chunks = []
    for d in docs:
        try:
            parts = splitter.split_text(d.content, metadata=d.metadata)
        except Exception:
            parts = []
        for p in parts:
            chunks.append(
                {
                    "text": p.text,
                    "source_doc": d.metadata.get("source") or d.metadata.get("filepath") or d.metadata.get("filename", ""),
                    "chunk_id": str(p.metadata.get("id") or f"{p.metadata.get('source', 'doc')}-{p.index}"),
                    "metadata": p.metadata,
                }
            )

    if store is None:
        store_kg_cfg = kg_cfg
        if output_path:
            store_kg_cfg = {**store_kg_cfg, "backend": backend or kg_cfg.get("backend", "sqlite"), "sqlite_path": output_path}
        if backend:
            store_kg_cfg = {**store_kg_cfg, "backend": backend}
        store = create_kg_store(store_kg_cfg)

    return _extract_and_store(
        chunks,
        llm=llm,
        store=store,
        kg_cfg=kg_cfg,
        documents=len(docs),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="构建知识图谱")
    parser.add_argument("--input", required=True, help="输入目录")
    parser.add_argument("--output", default=None, help="SQLite 路径（覆盖配置）")
    parser.add_argument("--backend", choices=["sqlite", "neo4j"], default=None)
    parser.add_argument("--limit", type=int, default=None, help="限制处理文档数")
    parser.add_argument("--config", default="config/config.yaml", help="配置文件路径")
    parser.add_argument("--use-llm", action="store_true", help="使用 LLM 抽取（需要本地模型）")
    parser.add_argument("--print-only", action="store_true", help="仅打印摘要，不写库")
    args = parser.parse_args()

    llm = None
    if args.use_llm:
        cfg = load_config(args.config)
        try:
            # 走统一工厂：支持 local / ollama / openai（见 src/llm_provider.py）
            from src.llm_provider import create_llm

            llm = create_llm(cfg.get("llm", {}))
        except Exception as exc:
            logger.warning("LLM 加载失败，将跳过抽取：%s", exc)
            llm = None

    if args.print_only:
        cfg = load_config(args.config)
        target = resolve_path(args.input)
        docs = load_directory(
            target,
            pdf_engine=cfg["document_loader"].get("pdf_engine", "pdfplumber"),
            ocr_cfg=cfg.get("document_loader", {}).get("ocr") or {},
            xiaomi_cfg=cfg.get("document_loader", {}).get("xiaomi") or {},
            vision_cfg=cfg.get("document_loader", {}).get("vision") or {},
        )
        if args.limit:
            docs = docs[: args.limit]
        summary = {
            "documents": len(docs),
            "input_dir": str(target),
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    summary = build(
        input_dir=args.input,
        output_path=args.output,
        backend=args.backend,
        limit=args.limit,
        llm=llm,
        config_path=args.config,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
