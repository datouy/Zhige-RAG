from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import neo4j
import numpy as np
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from api.routes import governance
from src.db.models import Base, DocumentRecord, DocumentVersion, KnowledgeBase
from src.kg.schema import Entity, Relation
from src.kg.store import Neo4jStore
from src.text_splitter import Chunk
from src.vector_store import ChromaStore
from src.version_service import deserialize_chunks, serialize_chunks


def test_neo4j_attributes_are_json_encoded_and_decoded(monkeypatch):
    class FakeResult:
        def __init__(self, rows):
            self.rows = rows

        def single(self):
            return self.rows[0] if self.rows else None

        def data(self):
            return self.rows

    class FakeDriver:
        def __init__(self):
            self.calls = []
            self.entity_row = None
            self.relation_row = None

        def session(self, database=None):
            del database
            return FakeSession(self)

        def close(self):
            return None

    class FakeTransaction:
        def __init__(self, driver):
            self.driver = driver

        def run(self, query, params):
            self.driver.calls.append((query, params))
            if 'MERGE (n:' in query:
                self.driver.entity_row = {
                    'name': params['name'],
                    'type': params['type'],
                    'description': params['description'],
                    'aliases': params['aliases'],
                    'attributes': params['attributes_json'],
                }
            elif 'MERGE (a)-' in query:
                self.driver.relation_row = {
                    'source': params['source'],
                    'target': params['target'],
                    'type': params['type'],
                    'description': params['description'],
                    'weight': params['weight'],
                    'attributes': params['attributes_json'],
                    'source_doc': params['source_doc'],
                    'confidence': params['confidence'],
                }
            return FakeResult([])

        def commit(self):
            return None

    class FakeSession:
        def __init__(self, driver):
            self.driver = driver

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def begin_transaction(self):
            return FakeTransaction(self.driver)

        def run(self, query, params):
            del params
            if 'r.attributes_json' in query:
                return FakeResult([self.driver.relation_row])
            return FakeResult([self.driver.entity_row])

    driver = FakeDriver()
    monkeypatch.setattr(neo4j.GraphDatabase, 'driver', lambda *args, **kwargs: driver)
    store = Neo4jStore('bolt://unused', 'neo4j', 'unused', tenant_id='tenant-a')
    entity_attributes = {'nested': {'level': 2}, 'enabled': True}
    relation_attributes = {'source_doc': 'policy.md', 'confidence': 0.75, 'nested': [1, 2]}

    assert store.upsert_entities(
        [Entity(name='Policy', type='Document', description='制度', attributes=entity_attributes)]
    ) == 1
    entity_params = driver.calls[-1][1]
    assert isinstance(entity_params['attributes_json'], str)
    assert json.loads(entity_params['attributes_json']) == entity_attributes
    assert store.get_entity('Policy').attributes == entity_attributes

    assert store.upsert_relations(
        [Relation(source='HR', target='Policy', type='OWNS', attributes=relation_attributes)]
    ) == 1
    relation_params = driver.calls[-1][1]
    assert isinstance(relation_params['attributes_json'], str)
    assert json.loads(relation_params['attributes_json']) == relation_attributes
    relation = store.get_relations('Policy', direction='out')[0]
    assert relation.attributes['nested'] == [1, 2]
    assert relation.attributes['source_doc'] == 'policy.md'


@pytest.fixture()
def version_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _seed_versions(db):
    kb = KnowledgeBase(
        id="kb-1",
        user_id="user-1",
        name="制度库",
        collection_name="kb-1",
        is_default=True,
    )
    record = DocumentRecord(
        id="doc-1",
        user_id="user-1",
        kb_id="kb-1",
        source="policy.md",
        title="差旅制度",
        file_ext=".md",
        doc_status="active",
        acl="*",
    )
    old_chunks = [Chunk("住宿标准 800 元", 0, {"source": "policy.md"})]
    new_chunks = [Chunk("住宿标准 1200 元", 0, {"source": "policy.md"})]
    current = DocumentVersion(
        id="version-1",
        user_id="user-1",
        kb_id="kb-1",
        document_id="doc-1",
        source="policy.md",
        version_no=1,
        doc_hash="hash-1",
        status="published",
        chunks_json=serialize_chunks(old_chunks),
        sidecar_json="{}",
    )
    pending = DocumentVersion(
        id="version-2",
        user_id="user-1",
        kb_id="kb-1",
        document_id="doc-1",
        source="policy.md",
        version_no=2,
        doc_hash="hash-2",
        status="pending_review",
        chunks_json=serialize_chunks(new_chunks),
        sidecar_json="{}",
        parent_version_id=current.id,
    )
    record.current_version_id = current.id
    db.add_all([kb, record, current, pending])
    db.commit()
    return record, kb, current, pending


def test_pending_version_publish_and_restore_update_current_pointer(version_db, monkeypatch):
    record, kb, current, pending = _seed_versions(version_db)
    published = []

    def fake_publish_chunks(*, record, kb, chunks, actor_id):
        published.append((record.id, kb["id"], [chunk.text for chunk in chunks], actor_id))
        return len(chunks)

    monkeypatch.setattr(governance, "_editable_document", lambda db, user, record_id: (record, {"id": kb.id, "collection_name": kb.collection_name, "owner_id": kb.user_id}))
    monkeypatch.setattr(governance, "_publish_chunks", fake_publish_chunks)
    monkeypatch.setattr(governance, "_invalidate_document_runtime", lambda kb: None)
    monkeypatch.setattr(
        governance,
        "get_audit_logger",
        lambda: SimpleNamespace(log=lambda *args, **kwargs: None),
    )
    user = SimpleNamespace(id="user-1")

    result = asyncio.run(
        governance.api_publish_document_version(
            "doc-1",
            "version-2",
            governance.PublishBody(change_note="审核通过"),
            user,
            version_db,
        )
    )
    version_db.refresh(record)
    version_db.refresh(pending)
    assert result["ingested"] == 1
    assert pending.status == "published"
    assert record.current_version_id == pending.id
    assert record.index_status == "indexed"
    assert published[-1][2] == ["住宿标准 1200 元"]

    restored_result = asyncio.run(
        governance.api_restore_document_version(
            "doc-1",
            current.id,
            governance.RestoreBody(change_note="恢复旧标准"),
            user,
            version_db,
        )
    )
    version_db.refresh(record)
    restored = version_db.get(DocumentVersion, restored_result["version"]["id"])
    assert restored is not None
    assert restored.status == "published"
    assert restored.parent_version_id == current.id
    assert record.current_version_id == restored.id
    assert [chunk.text for chunk in deserialize_chunks(restored.chunks_json)] == [
        "住宿标准 800 元"
    ]


def test_publish_failure_does_not_advance_current_pointer(version_db, monkeypatch):
    record, kb, current, pending = _seed_versions(version_db)
    monkeypatch.setattr(governance, "_editable_document", lambda db, user, record_id: (record, {"id": kb.id, "collection_name": kb.collection_name, "owner_id": kb.user_id}))

    def fail_publish_chunks(**kwargs):
        raise RuntimeError("vector write failed")

    monkeypatch.setattr(governance, "_publish_chunks", fail_publish_chunks)
    with pytest.raises(RuntimeError, match="vector write failed"):
        asyncio.run(
            governance.api_publish_document_version(
                "doc-1",
                pending.id,
                governance.PublishBody(),
                SimpleNamespace(id="user-1"),
                version_db,
            )
        )
    version_db.refresh(record)
    version_db.refresh(pending)
    assert record.current_version_id == current.id
    assert pending.status == "pending_review"


def test_vector_replacement_restores_previous_chunks_when_ledger_callback_fails(tmp_path):
    class Embedding:
        def encode(self, texts, **_kwargs):
            return np.asarray(
                [[1.0, float(len(str(text))), float(sum(str(text).encode("utf-8")) % 13)] for text in texts],
                dtype=np.float32,
            )

    store = ChromaStore(
        persist_directory=str(tmp_path),
        collection_name="compensation",
        embedding_model=Embedding(),
        hybrid_enabled=False,
    )
    store.add_chunks([Chunk("旧制度 800 元", 0, {"source": "policy.md", "acl": "*"})])

    def fail_ledger():
        raise RuntimeError("database ledger commit failed")

    with pytest.raises(RuntimeError, match="database ledger commit failed"):
        store.replace_chunks_for_sources(
            [Chunk("新制度 1200 元", 0, {"source": "policy.md", "acl": "*"})],
            ["policy.md"],
            fail_ledger,
        )

    restored = store.get_by_source("policy.md")
    assert [hit.text for hit in restored] == ["旧制度 800 元"]
    assert store.count() == 1
