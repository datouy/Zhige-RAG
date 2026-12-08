from __future__ import annotations

import pytest

from src.config.validator import VectorStoreConfig
from src.text_splitter import Chunk
from src.vector_store import create_vector_store
from src.vector_store_qdrant import QdrantStore


class _Embedding:
    dim = 4

    def encode(self, texts, batch_size=128):
        del batch_size
        vectors = []
        for text in texts:
            vectors.append(
                [
                    float("报销" in text),
                    float("审批" in text),
                    float("合同" in text),
                    float("安全" in text),
                ]
            )
        return vectors


def _store(name: str) -> QdrantStore:
    return QdrantStore(
        url=":memory:",
        collection_name=name,
        embedding_model=_Embedding(),
        dim=4,
    )


def test_qdrant_contract_acl_update_and_replacement_rollback():
    store = _store("contract")
    chunks = [
        Chunk("差旅报销需提供发票", 0, {"source": "hr.md", "acl": "hr", "doc_status": "active"}),
        Chunk("合同须经法务审批", 1, {"source": "legal.md", "acl": "legal", "doc_status": "active"}),
    ]
    assert store.add_chunks(chunks) == 2
    assert store.count() == 2
    hits = store.query("报销", top_k=5, where={"acl": {"$contains_any": ["hr"]}})
    assert [hit.text for hit in hits] == ["差旅报销需提供发票"]
    source_chunks = store.get_source_chunks("hr.md")
    assert len(source_chunks) == 1
    assert store.update_chunk(
        source_chunks[0].id,
        "差旅报销调整为 1200 元",
        {**source_chunks[0].metadata, "acl": "hr"},
    )
    assert store.get_chunk(source_chunks[0].id).text == "差旅报销调整为 1200 元"
    assert store.update_metadata_for_source("hr.md", {"doc_status": "expired"}) == 1
    assert not store.query(
        "报销",
        where={"doc_status": "active", "acl": {"$contains_any": ["hr"]}},
    )
    excluded = store.query(
        "审批",
        top_k=5,
        where={"doc_status": {"$ne": "expired"}},
    )
    assert [hit.text for hit in excluded] == ["合同须经法务审批"]

    def fail_commit():
        raise RuntimeError("ledger failed")

    with pytest.raises(RuntimeError, match="ledger failed"):
        store.replace_chunks_for_sources(
            [Chunk("临时安全制度", 0, {"source": "legal.md", "acl": "legal", "doc_status": "active"})],
            ["legal.md"],
            fail_commit,
        )
    restored = store.get_source_chunks("legal.md")
    assert [hit.text for hit in restored] == ["合同须经法务审批"]


def test_vector_factory_selects_qdrant_without_silent_fallback():
    store = create_vector_store(
        backend="qdrant",
        qdrant_url=":memory:",
        collection_name="factory",
        embedding_model=_Embedding(),
        dim=4,
    )
    assert isinstance(store, QdrantStore)


def test_qdrant_config_fields_are_accepted_by_startup_schema():
    config = VectorStoreConfig(
        backend="qdrant",
        qdrant_url="http://qdrant:6333",
        qdrant_api_key="",
    )
    assert config.backend == "qdrant"
    assert config.qdrant_url == "http://qdrant:6333"
