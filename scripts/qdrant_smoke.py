#!/usr/bin/env python
"""Verify the Qdrant adapter against a real Qdrant HTTP service."""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from importlib.metadata import version
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.text_splitter import Chunk
from src.vector_store_qdrant import QdrantStore


class _Embedding:
    dim = 4

    def encode(self, texts, batch_size=128):
        del batch_size
        return [
            [
                float("报销" in text or "差旅" in text),
                float("审批" in text or "合同" in text),
                float("安全" in text),
                float("制度" in text),
            ]
            for text in texts
        ]


def main() -> int:
    parser = argparse.ArgumentParser(description="真实 Qdrant 服务适配器冒烟测试")
    parser.add_argument("--url", default="http://127.0.0.1:6339")
    parser.add_argument("--api-key", default="")
    parser.add_argument("--output")
    args = parser.parse_args()
    name = f"zhige-smoke-{uuid.uuid4().hex}"
    store = QdrantStore(
        url=args.url,
        api_key=args.api_key,
        collection_name=name,
        embedding_model=_Embedding(),
        dim=4,
    )
    inserted = 0
    try:
        inserted = store.add_chunks(
            [
                Chunk("差旅报销需提供发票", 0, {"source": "hr.md", "acl": "hr", "doc_status": "active"}),
                Chunk("合同须经法务审批", 1, {"source": "legal.md", "acl": "legal", "doc_status": "active"}),
            ]
        )
        count = store.count()
        acl_hits = store.query("报销", top_k=5, where={"acl": {"$contains_any": ["hr"]}})
        source_hits = store.get_source_chunks("hr.md")
        metadata_updated = store.update_metadata_for_source("hr.md", {"doc_status": "expired"})
        excluded_hits = store.query("审批", top_k=5, where={"doc_status": {"$ne": "expired"}})
        result = {
            "kind": "qdrant-real-service-smoke",
            "url": args.url,
            "client_version": version("qdrant-client"),
            "inserted": inserted,
            "count": count,
            "acl_filter_texts": [hit.text for hit in acl_hits],
            "source_chunk_texts": [hit.text for hit in source_hits],
            "metadata_updated": metadata_updated,
            "ne_filter_texts": [hit.text for hit in excluded_hits],
            "passed": (
                inserted == 2
                and count == 2
                and [hit.text for hit in acl_hits] == ["差旅报销需提供发票"]
                and [hit.text for hit in source_hits] == ["差旅报销需提供发票"]
                and metadata_updated == 1
                and [hit.text for hit in excluded_hits] == ["合同须经法务审批"]
            ),
        }
    finally:
        store.client.delete_collection(store.collection_name)
    payload = json.dumps(result, ensure_ascii=False)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as stream:
            stream.write(payload)
    print(payload)
    return 0 if result["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
