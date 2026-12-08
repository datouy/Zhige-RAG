from __future__ import annotations

import asyncio
from types import SimpleNamespace

from api.routes import documents
from src.vector_store import Hit


class _Query:
    def __init__(self, record):
        self.record = record

    def filter(self, *args, **kwargs):
        return self

    def first(self):
        return self.record


class _Db:
    def __init__(self, record):
        self.record = record

    def query(self, model):
        return _Query(self.record)

    def expire_all(self):
        return None


class _Store:
    def __init__(self):
        self.hits = [
            Hit(
                "old-a",
                "酒店标准为 800 元",
                0.9,
                {"source": "policy.md", "acl": "hr", "page": 3, "page_bbox": "[1,2,3,4]"},
            ),
            Hit("old-b", "差旅需提前审批", 0.8, {"source": "policy.md", "acl": "hr"}),
        ]
        self.replaced = []

    def get_chunk(self, chunk_id, where=None):
        return next((hit for hit in self.hits if hit.id == chunk_id), None)

    def get_source_chunks(self, source, limit=10, offset=0):
        return list(self.hits)

    def replace_chunks_for_sources(self, chunks, sources, on_commit=None):
        self.replaced = (list(chunks), list(sources))
        if on_commit:
            on_commit()
        return len(chunks)


class _Audit:
    def log(self, *args, **kwargs):
        return None


def _fixture(monkeypatch):
    store = _Store()
    record = SimpleNamespace(
        id="record-1",
        source="policy.md",
        user_id="owner-1",
        kb_id="kb-1",
        title="差旅制度",
        acl="hr",
        doc_status="active",
        chunk_count=2,
    )
    kb = {"id": "kb-1", "owner_id": "owner-1", "collection_name": "owner_policy"}
    reports = []
    monkeypatch.setattr(documents, "_editable_document", lambda db, user, record_id: (record, kb))
    monkeypatch.setattr(documents, "_resolve_kb", lambda *args, **kwargs: kb)
    monkeypatch.setattr(documents, "get_runtime_config", lambda: {})
    monkeypatch.setattr(
        documents.TenantAwareFactory,
        "get_chroma_store_by_name",
        classmethod(lambda cls, name, cfg: store),
    )
    monkeypatch.setattr(documents, "_commit_ingestion_metadata", lambda *args: reports.append(args))
    monkeypatch.setattr(documents, "_invalidate_document_runtime", lambda kb: None)
    monkeypatch.setattr(documents, "get_audit_logger", lambda: _Audit())
    return store, record, reports


def test_bulk_chunk_split_and_merge_preserve_metadata_and_snapshot(monkeypatch):
    store, record, reports = _fixture(monkeypatch)
    result = asyncio.run(
        documents.replace_document_chunks(
            record.id,
            documents.BulkChunkBody(
                chunks=[
                    documents.BulkChunkItem(source_id="old-a", text="酒店标准为 800 元"),
                    documents.BulkChunkItem(text="超出部分自理"),
                    documents.BulkChunkItem(source_id="old-b", text="差旅需提前审批"),
                ]
            ),
            SimpleNamespace(id="editor-1"),
            _Db(record),
        )
    )
    chunks, sources = store.replaced
    assert result["chunks"] == 3
    assert sources == ["policy.md"]
    assert [chunk.metadata["chunk_index"] for chunk in chunks] == [0, 1, 2]
    assert all(chunk.metadata["acl"] == "hr" for chunk in chunks)
    assert reports[0][2]["snapshot_version"] is True


def test_single_chunk_correction_uses_atomic_bulk_contract(monkeypatch):
    store, record, reports = _fixture(monkeypatch)
    result = asyncio.run(
        documents.update_document_chunk(
            "old-a",
            documents.ChunkUpdateBody(text="酒店标准调整为 1000 元"),
            kb_id="kb-1",
            current_user=SimpleNamespace(id="editor-1"),
            db=_Db(record),
        )
    )
    chunks, sources = store.replaced
    assert result["chunks"] == 2
    assert sources == ["policy.md"]
    assert chunks[0].text == "酒店标准调整为 1000 元"
    assert chunks[1].text == "差旅需提前审批"
    assert "page_bbox" not in chunks[0].metadata
    assert chunks[0].metadata["page"] == 3
    assert chunks[0].metadata["page_bbox_stale_after_edit"] is True
    assert reports[0][2]["snapshot_version"] is True
