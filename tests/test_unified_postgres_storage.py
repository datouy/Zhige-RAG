from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

from src.db.models import (
    Base,
    DocumentRecord,
    DocumentVersion,
    KGEntityRecord,
    KGRelationRecord,
    KnowledgeBase,
    StoredDocumentBlob,
)
from src.kg.schema import Entity, Relation
from src.kg.store import PostgresGraphStore
from src.raw_storage import (
    activate_blob,
    discard_pending_blob,
    find_active_blob,
    mark_source_blobs_orphaned,
    store_pending_blob,
)
from src.vector_store_pgvector import (
    PgVectorStore,
    _advisory_lock_key,
    _bind_numbered_where,
    _where_to_sql,
)


ROOT = Path(__file__).resolve().parents[1]


class _Encoded(list):
    def tolist(self):
        return [list(row) for row in self]


class _Embedding:
    dim = 4

    def encode(self, texts, batch_size=None):
        vectors = []
        for text in texts:
            value = str(text)
            vectors.append(
                [
                    1.0 if "合同" in value else 0.0,
                    1.0 if "审批" in value else 0.0,
                    1.0 if "年假" in value else 0.0,
                    0.1,
                ]
            )
        return _Encoded(vectors)


class _Chunk:
    def __init__(self, text, metadata, index=0):
        self.text = text
        self.metadata = dict(metadata)
        self.index = index


def _sqlite_engine(tmp_path, name="unified.db"):
    engine = create_engine(
        f"sqlite:///{tmp_path / name}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    return engine


def _store(engine):
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    return PgVectorStore(
        engine=engine,
        session_factory=factory,
        collection_name="unified_test",
        embedding_model=_Embedding(),
        hybrid_enabled=True,
        hybrid_fetch_k=8,
        allow_sqlite_compat=True,
    )


def _chunks(source="doc1.md", kb_id="kb1"):
    return [
        _Chunk(
            "合同审批流程需要两级负责人确认。",
            {
                "source": source,
                "title": source,
                "kb_id": kb_id,
                "doc_status": "active",
                "acl": "*",
                "chunk_index": 0,
            },
            index=0,
        ),
        _Chunk(
            "审批通过后进入归档。",
            {
                "source": source,
                "title": source,
                "kb_id": kb_id,
                "doc_status": "active",
                "acl": "*",
                "chunk_index": 1,
            },
            index=1,
        ),
    ]


def test_pgvector_unified_store_crud_hybrid_and_metadata_filters(tmp_path):
    engine = _sqlite_engine(tmp_path)
    store = _store(engine)

    assert store.transaction_mode == "sql_acid"
    assert store.shared_storage is False
    assert store.add_chunks(_chunks()) == 2
    assert store.add_chunks(
        [
            _Chunk(
                "年假制度说明。",
                {
                    "source": "doc2.md",
                    "kb_id": "kb1",
                    "doc_status": "active",
                    "acl": "*",
                    "chunk_index": 0,
                },
                index=0,
            )
        ]
    ) == 1
    assert store.count() == 3

    hits = store.query(
        "合同审批",
        top_k=2,
        where={"$and": [{"doc_status": "active"}, {"acl": {"$in": ["*"]}}]},
    )
    assert hits and hits[0].metadata["source"] == "doc1.md"
    hybrid = store.query("年假", top_k=2)
    assert hybrid and hybrid[0].metadata["source"] == "doc2.md"
    assert hybrid[0].metadata.get("_fusion_rank") == 0

    doc1 = store.get_by_source("doc1.md")
    assert [hit.metadata["chunk_index"] for hit in doc1] == [0, 1]
    fetched = store.get_by_ids([doc1[0].id], limit=1)
    assert fetched[0].id == doc1[0].id
    assert store.get_by_source("doc1.md", limit=1)[0].metadata["chunk_index"] == 0

    assert store.update_metadata_for_source("doc1.md", {"doc_status": "draft"}) == 2
    active_hits = store.query("合同审批", top_k=5, where={"doc_status": "active"})
    assert {hit.metadata["source"] for hit in active_hits} == {"doc2.md"}
    source_groups = store.get_by_sources(
        ["doc1.md", "doc2.md"], where={"doc_status": "active"}
    )
    assert "doc1.md" not in source_groups and len(source_groups["doc2.md"]) == 1

    store.upsert_chunk(
        doc1[0].id,
        text_value="合同审批流程已更新为三级确认。",
        metadata={**doc1[0].metadata, "doc_status": "active"},
    )
    updated = store.get_by_ids([doc1[0].id])[0]
    assert "三级确认" in updated.text
    assert updated.metadata["doc_status"] == "active"
    assert store.count() == 3

    assert store.delete_by_sources(["doc2.md"]) == 1
    assert store.count() == 2
    assert store.list_sources() == [{"source": "doc1.md", "chunks": 2}]
    assert store.has_doc_status_metadata() is True

    store.reset()
    assert store.count() == 0
    engine.dispose()


def test_pgvector_dimension_index_is_deferred_outside_external_write_transaction(
    tmp_path, monkeypatch
):
    engine = _sqlite_engine(tmp_path)
    store = _store(engine)
    indexed: list[int] = []
    monkeypatch.setattr(
        store,
        "_ensure_dimension_index",
        lambda dimension: indexed.append(dimension),
    )

    store.is_postgres = True
    store._schedule_dimension_index(4, external_session=True)
    assert indexed == []
    assert store._pending_dimensions == {4}
    store._schedule_dimension_index(4, external_session=False)
    assert indexed == [4]

    store.is_postgres = False
    store.add_chunks(_chunks("doc1.md"))
    queried: list[int] = []
    monkeypatch.setattr(
        store,
        "_ensure_dimensions_indexed",
        lambda dimensions: queried.extend(int(value) for value in dimensions),
    )
    assert store.query("合同审批", top_k=1)
    assert queried == [4]
    engine.dispose()


def test_metadata_filter_sql_is_parameterized_and_fails_closed():
    injected = "x' OR 1=1 --"
    where_sql, params = _where_to_sql({injected: "v"})
    assert injected not in where_sql
    assert "%s" in where_sql
    assert params == [injected, "v"]

    numbered_sql, named = _bind_numbered_where(
        {"$or": [{"acl": {"$in": ["*", "finance"]}}, {"doc_status": {"$ne": "draft"}}]}
    )
    assert "%s" not in numbered_sql
    assert ":m0" in numbered_sql and ":m1" in numbered_sql
    assert any(value == ["*", "finance"] for value in named.values())

    with pytest.raises(ValueError, match="不支持的算子"):
        _where_to_sql({"doc_status": {"$regex": "x"}})
    with pytest.raises(ValueError, match="顶层算子"):
        _where_to_sql({"$nor": []})


def test_pg_advisory_lock_key_is_unambiguous_and_postgres_text_safe():
    first = _advisory_lock_key("a:b", "c")
    second = _advisory_lock_key("a", "b:c")
    assert first != second
    assert "\x00" not in first and "\x00" not in second
    assert first == "3:a:bc" and second == "1:ab:c"


def test_unified_transaction_commits_and_rolls_back_chunks_ledger_and_blob(tmp_path):
    engine = _sqlite_engine(tmp_path)
    store = _store(engine)
    factory = store.session_factory

    session = factory()
    try:
        with session.begin():
            inserted = store.replace_chunks_for_sources(
                _chunks("a.md"), ["a.md"], session=session
            )
            blob_id = store_pending_blob(
                session,
                user_id="u1",
                kb_id="kb1",
                source="a.md",
                original_name="a.md",
                content=b"original-a",
            )
            record = DocumentRecord(
                user_id="u1",
                kb_id="kb1",
                source="a.md",
                title="A",
                doc_status="active",
                acl="*",
                chunk_count=2,
                file_ext=".md",
            )
            session.add(record)
            session.flush()
            activate_blob(session, blob_id, document_id=record.id)
        assert inserted == 2
    finally:
        session.close()

    assert store.count() == 2
    check = factory()
    try:
        assert check.query(DocumentRecord).count() == 1
        blob = find_active_blob(check, user_id="u1", kb_id="kb1", source="a.md")
        assert blob is not None and blob.content == b"original-a"
    finally:
        check.close()

    failed_id = ""
    session = factory()
    try:
        with pytest.raises(RuntimeError, match="boom"):
            with session.begin():
                store.replace_chunks_for_sources(
                    _chunks("b.md"), ["b.md"], session=session
                )
                failed_id = store_pending_blob(
                    session,
                    user_id="u1",
                    kb_id="kb1",
                    source="b.md",
                    original_name="b.md",
                    content=b"original-b",
                )
                check_rec = DocumentRecord(
                    user_id="u1",
                    kb_id="kb1",
                    source="b.md",
                    title="B",
                    doc_status="active",
                    acl="*",
                    chunk_count=2,
                )
                session.add(check_rec)
                session.flush()
                activate_blob(session, failed_id, document_id=check_rec.id)
                raise RuntimeError("boom")
    finally:
        session.close()

    assert store.count() == 2
    verify = factory()
    try:
        sources = {hit.metadata["source"] for hit in store.get_by_source("b.md")}
        assert "b.md" not in sources
        assert (
            verify.query(DocumentRecord).filter(DocumentRecord.source == "b.md").count()
            == 0
        )
        assert verify.query(StoredDocumentBlob).filter(StoredDocumentBlob.id == failed_id).count() == 0
    finally:
        verify.close()
    engine.dispose()


def test_replace_changed_sources_uses_one_acid_transaction_with_blob_and_version(tmp_path, monkeypatch):
    from api.routes import chat_ingest
    from src import version_service

    engine = _sqlite_engine(tmp_path)
    store = _store(engine)
    factory = store.session_factory

    seed = factory()
    try:
        with seed.begin():
            seed.add(
                KnowledgeBase(
                    id="kb1",
                    user_id="u1",
                    name="制度库",
                    description="",
                    collection_name="unified_test",
                    is_default=True,
                )
            )
            blob_id = store_pending_blob(
                seed,
                user_id="u1",
                kb_id="kb1",
                source="doc1.md",
                original_name="原始文件.md",
                content=b"doc1-original",
            )
    finally:
        seed.close()

    report = {
        "raw_blob_id": blob_id,
        "actor_id": "u1",
        "change_note": "首次入库",
        "snapshot_version": True,
        "table_assets": [],
    }
    inserted, incremental = chat_ingest._replace_changed_sources(
        store=store,
        user_id="u1",
        kb_id="kb1",
        chunks=_chunks("doc1.md"),
        report=report,
    )
    assert inserted == 2
    assert incremental["changed"] == 1
    assert len(report.get("versions") or []) == 1
    assert store.count() == 2

    verify = factory()
    try:
        record = verify.query(DocumentRecord).filter(DocumentRecord.source == "doc1.md").one()
        blob = verify.get(StoredDocumentBlob, blob_id)
        assert blob.status == "active"
        assert blob.document_id == record.id
        versions = verify.query(DocumentVersion).filter(DocumentVersion.document_id == record.id).all()
        assert len(versions) == 1
        assert json.loads(versions[0].sidecar_json or "{}").get("raw_blob_id") == blob_id
        kb = verify.get(KnowledgeBase, "kb1")
        assert kb.chunk_count == 2 and kb.doc_count == 1
    finally:
        verify.close()

    # 第二个来源在版本快照阶段失败：向量、台账与 blob 都必须一起回滚。
    seed = factory()
    try:
        with seed.begin():
            failed_blob = store_pending_blob(
                seed,
                user_id="u1",
                kb_id="kb1",
                source="doc2.md",
                original_name="second.md",
                content=b"doc2-original",
            )
    finally:
        seed.close()

    real_create = version_service.create_version_snapshot

    def _boom(*args, **kwargs):
        raise RuntimeError("version store unavailable")

    monkeypatch.setattr(version_service, "create_version_snapshot", _boom)
    report2 = {
        "raw_blob_id": failed_blob,
        "actor_id": "u1",
        "snapshot_version": True,
        "table_assets": [],
    }
    second_chunk = [
        _Chunk(
            "年假制度说明。",
            {
                "source": "doc2.md",
                "title": "doc2.md",
                "kb_id": "kb1",
                "doc_status": "active",
                "acl": "*",
                "chunk_index": 0,
            },
        )
    ]
    with pytest.raises(RuntimeError, match="version store unavailable"):
        chat_ingest._replace_changed_sources(
            store=store,
            user_id="u1",
            kb_id="kb1",
            chunks=second_chunk,
            report=report2,
        )
    monkeypatch.setattr(version_service, "create_version_snapshot", real_create)

    assert store.count() == 2
    verify = factory()
    try:
        assert store.get_by_source("doc2.md") == []
        assert (
            verify.query(DocumentRecord).filter(DocumentRecord.source == "doc2.md").count()
            == 0
        )
        blob2 = verify.get(StoredDocumentBlob, failed_blob)
        assert blob2.status == "pending" and blob2.document_id is None
        kb = verify.get(KnowledgeBase, "kb1")
        assert kb.chunk_count == 2 and kb.doc_count == 1
    finally:
        verify.close()
    engine.dispose()


def test_batch_blob_activation_on_unchanged_sources_and_version_sidecar(tmp_path):
    from api.routes import chat_ingest

    engine = _sqlite_engine(tmp_path, "batch.db")
    store = _store(engine)
    factory = store.session_factory

    seed = factory()
    try:
        with seed.begin():
            seed.add(
                KnowledgeBase(
                    id="kb1",
                    user_id="u1",
                    name="批量库",
                    description="",
                    collection_name="unified_test",
                    is_default=True,
                )
            )
            first_blobs = {}
            for source in ("doc1.md", "doc2.md"):
                first_blobs[source] = store_pending_blob(
                    seed,
                    user_id="u1",
                    kb_id="kb1",
                    source=source,
                    original_name=source,
                    content=f"{source}-v1".encode(),
                )
    finally:
        seed.close()

    all_chunks = _chunks("doc1.md") + _chunks("doc2.md")
    report = {
        "raw_blob_ids": first_blobs,
        "actor_id": "u1",
        "change_note": "批量首次入库",
        "snapshot_version": True,
        "table_assets": [],
    }
    inserted, incremental = chat_ingest._replace_changed_sources(
        store=store,
        user_id="u1",
        kb_id="kb1",
        chunks=all_chunks,
        report=report,
    )
    assert inserted == 4 and incremental["changed"] == 2

    verify = factory()
    try:
        records = {
            row.id: row.source
            for row in verify.query(DocumentRecord).all()
        }
        versions = verify.query(DocumentVersion).all()
        assert len(versions) == 2
        sidecar_blobs = {
            records[version.document_id]: json.loads(version.sidecar_json or "{}").get("raw_blob_id")
            for version in versions
        }
        assert sidecar_blobs == first_blobs
        for blob_id in first_blobs.values():
            assert verify.get(StoredDocumentBlob, blob_id).status == "active"
    finally:
        verify.close()

    # 内容未变化的批量重传：新原文仍必须在同一事务中激活并取代旧 blob，
    # 且不新增向量或版本快照。
    reseed = factory()
    try:
        with reseed.begin():
            second_blobs = {
                source: store_pending_blob(
                    reseed,
                    user_id="u1",
                    kb_id="kb1",
                    source=source,
                    original_name=source,
                    content=f"{source}-v2".encode(),
                )
                for source in ("doc1.md", "doc2.md")
            }
    finally:
        reseed.close()

    report2 = {
        "raw_blob_ids": second_blobs,
        "actor_id": "u1",
        "snapshot_version": True,
        "table_assets": [],
    }
    inserted2, incremental2 = chat_ingest._replace_changed_sources(
        store=store,
        user_id="u1",
        kb_id="kb1",
        chunks=_chunks("doc1.md") + _chunks("doc2.md"),
        report=report2,
    )
    assert inserted2 == 0 and incremental2["unchanged"] == 2

    verify = factory()
    try:
        for source in ("doc1.md", "doc2.md"):
            assert verify.get(StoredDocumentBlob, first_blobs[source]).status == "superseded"
            assert verify.get(StoredDocumentBlob, second_blobs[source]).status == "active"
        assert verify.query(DocumentVersion).count() == 2
    finally:
        verify.close()
    engine.dispose()


def test_raw_blob_lifecycle_and_discard(tmp_path):
    engine = _sqlite_engine(tmp_path)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = factory()
    try:
        first = store_pending_blob(
            db,
            user_id="u1",
            kb_id="kb1",
            source="contract.md",
            original_name="合同.md",
            content=b"v1",
        )
        db.commit()
        assert find_active_blob(db, user_id="u1", kb_id="kb1", source="contract.md") is None
        assert discard_pending_blob(first, db=db) is True
        db.commit()
        assert db.get(StoredDocumentBlob, first) is None

        first = store_pending_blob(
            db,
            user_id="u1",
            kb_id="kb1",
            source="contract.md",
            original_name="合同.md",
            content=b"v1",
        )
        db.commit()
        assert activate_blob(db, first, document_id="doc1").status == "active"
        db.commit()

        second = store_pending_blob(
            db,
            user_id="u1",
            kb_id="kb1",
            source="contract.md",
            original_name="合同.md",
            content=b"v2",
        )
        db.commit()
        activate_blob(db, second, document_id="doc1")
        db.commit()
        assert db.get(StoredDocumentBlob, first).status == "superseded"
        active = find_active_blob(db, user_id="u1", kb_id="kb1", source="contract.md")
        assert active is not None and active.id == second and active.content == b"v2"

        assert (
            mark_source_blobs_orphaned(
                db, user_id="u1", kb_id="kb1", source="contract.md", purge=False
            )
            == 1
        )
        db.commit()
        assert find_active_blob(db, user_id="u1", kb_id="kb1", source="contract.md") is None
        assert discard_pending_blob(first, db=db) is False
    finally:
        db.close()
        engine.dispose()


def test_postgres_graph_store_crud_is_tenant_scoped_and_requires_pg_in_production(tmp_path):
    engine = _sqlite_engine(tmp_path)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    with pytest.raises(RuntimeError, match="PostgreSQL"):
        PostgresGraphStore(tenant_id="u1", session_factory=factory, engine=engine)

    store = PostgresGraphStore(
        tenant_id="u1",
        session_factory=factory,
        engine=engine,
        allow_sqlite_compat=True,
    )
    other = PostgresGraphStore(
        tenant_id="u2",
        session_factory=factory,
        engine=engine,
        allow_sqlite_compat=True,
    )
    assert store.transaction_mode == "sql_acid"
    assert store.shared_storage is False

    assert (
        store.upsert_entities(
            [
                Entity(name="智阁", type="Product", description="知识库", aliases=["Zhige"], attributes={"k": 1}),
                Entity(name="智阁", type="Product", description="", aliases=["知阁"], attributes={"v": 2}),
                Entity(name="合同", type="Document", description="合同审批", aliases=[], attributes={}),
            ]
        )
        == 2
    )
    entity = store.get_entity("智阁")
    assert entity is not None
    assert set(entity.aliases) == {"Zhige", "知阁"}
    assert entity.attributes == {"k": 1, "v": 2}
    assert [item.name for item in store.find_entities_by_name("合同")] == ["合同"]

    count = store.upsert_relations(
        [
            Relation(
                source="智阁",
                target="合同",
                type="MANAGES",
                description="管理合同",
                weight=0.8,
                attributes={"source_doc": "a.md", "confidence": 0.9, "chunk_id": "c1"},
            ),
            Relation(source="新实体", target="智阁", type="PART_OF", description="", weight=1.0),
        ]
    )
    assert count == 2
    rels = store.get_relations("智阁", direction="both")
    assert {rel.type for rel in rels} == {"MANAGES", "PART_OF"}
    out = store.get_relations("智阁", direction="out")
    assert len(out) == 1 and out[0].attributes["source_doc"] == "a.md"
    incoming = store.get_relations("智阁", direction="in")
    assert len(incoming) == 1 and incoming[0].source == "新实体"
    assert store.count() == {"entities": 3, "relations": 2}

    rows = store.query_cypher(
        "MATCH (a:Entity)-[r:MANAGES]->(b:Entity) RETURN a, r"
    )
    assert rows and rows[0]["a"]["name"] == "智阁"

    assert other.count() == {"entities": 0, "relations": 0}
    store.clear()
    assert store.count() == {"entities": 0, "relations": 0}
    assert factory().query(KGEntityRecord).count() == 0
    assert factory().query(KGRelationRecord).count() == 0
    engine.dispose()


def test_report_blob_activation_rejects_cross_tenant_attachment(tmp_path):
    from api.routes.chat_ingest import _activate_report_blobs

    engine = _sqlite_engine(tmp_path, "tenant-blob.db")
    store = _store(engine)
    factory = store.session_factory
    with factory() as db:
        with db.begin():
            foreign_blob = store_pending_blob(
                db,
                user_id="u2",
                kb_id="kb2",
                source="shared-name.md",
                original_name="shared-name.md",
                content=b"foreign-tenant-original",
            )

    forged_record = DocumentRecord(
        id="record-u1",
        user_id="u1",
        kb_id="kb1",
        source="shared-name.md",
        title="shared-name.md",
        doc_status="active",
        acl="*",
        chunk_count=1,
    )
    with factory() as db:
        with pytest.raises(RuntimeError, match="不属于当前用户"):
            with db.begin():
                _activate_report_blobs(
                    db,
                    {"raw_blob_id": foreign_blob},
                    {"shared-name.md": forged_record},
                    user_id="u1",
                    kb_id="kb1",
                )
    with factory() as db:
        blob = db.get(StoredDocumentBlob, foreign_blob)
        assert blob is not None
        assert blob.status == "pending"
        assert blob.document_id is None
    engine.dispose()


def _set_ha_env(monkeypatch):
    monkeypatch.setenv("ZHIGE_DEPLOYMENT_MODE", "ha")
    monkeypatch.setenv("VECTOR_STORE_BACKEND", "pgvector")
    monkeypatch.setenv("KG_BACKEND", "postgres")
    monkeypatch.setenv("KG_ENABLED", "true")
    monkeypatch.setenv("RAW_STORAGE_BACKEND", "postgres")
    monkeypatch.setenv("INGEST_JOB_BACKEND", "sql")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@postgres:5432/zhige")
    monkeypatch.setenv("REDIS_URL", "redis://redis:6379/0")
    monkeypatch.setenv("CACHE_STORAGE_URL", "redis://redis:6379/0")
    monkeypatch.setenv("RATE_LIMIT_STORAGE_URL", "redis://redis:6379/0")


def test_runtime_profile_derives_ha_from_actual_storage_combination(monkeypatch):
    from src.runtime_profile import deployment_profile, validate_runtime_profile

    _set_ha_env(monkeypatch)
    cfg = {
        "vector_store": {"backend": "pgvector"},
        "raw_storage": {"backend": "postgres"},
        "knowledge_graph": {"backend": "postgres", "enabled": True},
    }
    profile = deployment_profile(cfg)
    assert profile["ha_supported"] is True
    assert profile["topology"] == "shared-state-ha"
    assert profile["horizontal_scaling_supported"] is True
    assert profile["rolling_upgrade_supported"] is True
    assert profile["transaction_mode"] == "postgres_acid"
    assert profile["lexical_backend"] == "postgres_fts"
    assert profile["raw_backend"] == "postgres"
    assert profile["reasons"] == []
    assert validate_runtime_profile(cfg)["ha_supported"] is True

    # 关闭自动建图不会关闭图谱 API；其后端仍可懒创建本地 SQLite 时，
    # 不能宣称应用副本已经完全无本地单写状态。
    monkeypatch.setenv("KG_ENABLED", "false")
    monkeypatch.setenv("KG_BACKEND", "sqlite")
    disabled_sqlite = deployment_profile(cfg)
    assert disabled_sqlite["ha_supported"] is False
    assert disabled_sqlite["transaction_mode"] == "compensating"
    assert any("SQLite" in reason for reason in disabled_sqlite["reasons"])

    # 只有显式换到共享 PostgreSQL 图谱后，关闭自动建图才是真正的无本地图库。
    monkeypatch.setenv("KG_BACKEND", "postgres")
    disabled_postgres = deployment_profile(cfg)
    assert disabled_postgres["ha_supported"] is True
    assert disabled_postgres["transaction_mode"] == "postgres_acid"

    monkeypatch.setenv("KG_ENABLED", "true")


@pytest.mark.parametrize(
    ("env_name", "env_value", "reason_fragment"),
    [
        ("VECTOR_STORE_BACKEND", "chroma", "本地 Chroma"),
        ("KG_BACKEND", "sqlite", "本地 SQLite 知识图谱"),
        ("RAW_STORAGE_BACKEND", "local", "本地原始文件目录"),
        ("INGEST_JOB_BACKEND", "json", "本地文件入库任务"),
        ("CACHE_STORAGE_URL", "", "Redis"),
    ],
)
def test_runtime_profile_fails_closed_for_incomplete_ha(
    monkeypatch, env_name, env_value, reason_fragment
):
    from src.runtime_profile import deployment_profile, validate_runtime_profile

    _set_ha_env(monkeypatch)
    monkeypatch.setenv(env_name, env_value)
    if env_name == "CACHE_STORAGE_URL":
        monkeypatch.delenv("CACHE_STORAGE_URL", raising=False)
        monkeypatch.delenv("RATE_LIMIT_STORAGE_URL", raising=False)
        monkeypatch.delenv("REDIS_URL", raising=False)

    cfg = {
        "vector_store": {"backend": "pgvector"},
        "raw_storage": {"backend": "postgres"},
        "knowledge_graph": {"backend": "postgres", "enabled": True},
    }
    profile = deployment_profile(cfg)
    assert profile["ha_supported"] is False
    assert profile["topology"] == "single-node"
    assert any(reason_fragment in reason for reason in profile["reasons"])
    with pytest.raises(RuntimeError, match="本地单写存储") as caught:
        validate_runtime_profile(cfg)
    assert reason_fragment in str(caught.value)


def test_kubernetes_and_compose_defaults_use_shared_postgres_storage():
    configmap = next(
        doc
        for doc in yaml.safe_load_all(
            (ROOT / "k8s" / "configmap.yaml").read_text(encoding="utf-8")
        )
        if doc and doc.get("kind") == "ConfigMap"
    )
    data = configmap["data"]
    assert data["ZHIGE_DEPLOYMENT_MODE"] == "ha"
    assert data["VECTOR_STORE_BACKEND"] == "pgvector"
    assert data["KG_BACKEND"] == "postgres"
    assert data["KG_ENABLED"] == "true"
    assert data["RAW_STORAGE_BACKEND"] == "postgres"
    assert data["INGEST_JOB_BACKEND"] == "sql"

    deployment = next(
        doc
        for doc in yaml.safe_load_all(
            (ROOT / "k8s" / "deployment.yaml").read_text(encoding="utf-8")
        )
        if doc and doc.get("kind") == "Deployment"
    )
    spec = deployment["spec"]
    assert spec["replicas"] >= 3
    assert spec["strategy"]["type"] == "RollingUpdate"
    assert spec["strategy"]["rollingUpdate"]["maxUnavailable"] == 0
    pod = spec["template"]["spec"]
    assert all("persistentVolumeClaim" not in volume for volume in pod["volumes"])
    names = {container["name"] for container in pod["containers"]}
    assert {"api", "ingest-worker"} <= names

    hpa = next(
        doc
        for doc in yaml.safe_load_all(
            (ROOT / "k8s" / "hpa.yaml").read_text(encoding="utf-8")
        )
        if doc and doc.get("kind") == "HorizontalPodAutoscaler"
    )
    assert hpa["spec"]["minReplicas"] >= 2
    assert hpa["spec"]["maxReplicas"] >= 4
    pdb = next(
        doc
        for doc in yaml.safe_load_all(
            (ROOT / "k8s" / "hpa.yaml").read_text(encoding="utf-8")
        )
        if doc and doc.get("kind") == "PodDisruptionBudget"
    )
    assert pdb["spec"]["minAvailable"] == 1

    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    api_env = compose["services"]["api"]["environment"]
    worker_env = compose["services"]["ingest-worker"]["environment"]
    for env in (api_env, worker_env):
        assert any(item.startswith("VECTOR_STORE_BACKEND=") and "pgvector" in item for item in env)
        assert any(item.startswith("KG_BACKEND=") and "postgres" in item for item in env)
        assert any(item.startswith("RAW_STORAGE_BACKEND=") and "postgres" in item for item in env)
    assert "pgvector" in compose["services"]["postgres"]["image"]


def test_migration_011_upgrades_and_downgrades_shared_storage(tmp_path, monkeypatch):
    from alembic import command
    from alembic.config import Config

    db_path = tmp_path / "alembic_shared.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "alembic"))
    command.stamp(config, "010_ingest_job_sql")
    command.upgrade(config, "011_shared_rag_storage")

    engine = create_engine(f"sqlite:///{db_path}")
    tables = set(inspect(engine).get_table_names())
    assert {
        "rag_chunks",
        "rag_collection_revisions",
        "stored_document_blobs",
        "kg_entities",
        "kg_relations",
    } <= tables
    engine.dispose()

    command.downgrade(config, "010_ingest_job_sql")
    engine = create_engine(f"sqlite:///{db_path}")
    tables = set(inspect(engine).get_table_names())
    assert not {
        "rag_chunks",
        "rag_collection_revisions",
        "stored_document_blobs",
        "kg_entities",
        "kg_relations",
    } & tables
    engine.dispose()


def test_replace_chunks_with_callback_uses_external_transaction(tmp_path):
    from src.ingest_transaction import replace_chunks_with_callback

    engine = _sqlite_engine(tmp_path)
    store = _store(engine)
    factory = store.session_factory

    db = factory()
    try:
        with pytest.raises(RuntimeError, match="abort"):
            with db.begin():
                replace_chunks_with_callback(
                    store,
                    _chunks("tx.md"),
                    ["tx.md"],
                    metadata_writer=lambda tx: tx.add(
                        DocumentRecord(
                            user_id="u1",
                            kb_id="kb1",
                            source="tx.md",
                            title="TX",
                            doc_status="active",
                            acl="*",
                            chunk_count=2,
                        )
                    ),
                    session=db,
                )
                raise RuntimeError("abort")
    finally:
        db.close()
    assert store.count() == 0
    verify = factory()
    try:
        assert verify.query(DocumentRecord).count() == 0
    finally:
        verify.close()

    db = factory()
    try:
        with db.begin():
            insert_count = replace_chunks_with_callback(
                store,
                _chunks("tx.md"),
                ["tx.md"],
                metadata_writer=lambda tx: tx.add(
                    DocumentRecord(
                        user_id="u1",
                        kb_id="kb1",
                        source="tx.md",
                        title="TX",
                        doc_status="active",
                        acl="*",
                        chunk_count=2,
                    )
                ),
                session=db,
            )
        assert insert_count == 2
    finally:
        db.close()
    assert store.count() == 2
    verify = factory()
    try:
        assert verify.query(DocumentRecord).count() == 1
    finally:
        verify.close()
    engine.dispose()


def test_postgres_graph_store_list_filters_are_tenant_scoped(tmp_path):
    engine = _sqlite_engine(tmp_path)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    store = PostgresGraphStore(
        tenant_id="u1",
        session_factory=factory,
        engine=engine,
        allow_sqlite_compat=True,
    )
    other = PostgresGraphStore(
        tenant_id="u2",
        session_factory=factory,
        engine=engine,
        allow_sqlite_compat=True,
    )
    store.upsert_entities(
        [
            Entity(name="智阁", type="Product"),
            Entity(name="合同", type="Document"),
            Entity(name="年假", type="Policy"),
        ]
    )
    store.upsert_relations(
        [
            Relation(source="智阁", target="合同", type="MANAGES"),
            Relation(source="智阁", target="年假", type="GOVERNS"),
        ]
    )
    other.upsert_entities([Entity(name="外部实体", type="Product")])

    assert [item.name for item in store.list_entities(entity_type="Product")] == ["智阁"]
    assert {item.name for item in store.list_entities()} == {"智阁", "合同", "年假"}
    assert len(store.list_entities(limit=1)) == 1
    assert {item.type for item in store.list_relations(source="智阁")} == {
        "MANAGES",
        "GOVERNS",
    }
    assert [item.type for item in store.list_relations(target="合同")] == ["MANAGES"]
    assert [item.source for item in store.list_relations(relation_type="GOVERNS")] == ["智阁"]
    assert [item.name for item in other.list_entities()] == ["外部实体"]
    assert other.list_relations() == []
    assert "外部实体" not in {item.name for item in store.list_entities()}
    engine.dispose()


def test_publish_version_rolls_back_vectors_and_version_state_together(tmp_path, monkeypatch):
    from api.routes import governance
    from src.factories import TenantAwareFactory

    engine = _sqlite_engine(tmp_path)
    store = _store(engine)
    store.collection_name = "kbcol"
    factory = store.session_factory

    seed = factory()
    try:
        with seed.begin():
            seed.add(
                KnowledgeBase(
                    id="kb1",
                    user_id="u1",
                    name="制度库",
                    description="",
                    collection_name="kbcol",
                    is_default=False,
                )
            )
            seed.add(
                DocumentRecord(
                    id="doc1",
                    user_id="u1",
                    kb_id="kb1",
                    source="doc1.md",
                    title="D",
                    doc_status="active",
                    acl="*",
                    chunk_count=0,
                    file_ext=".md",
                )
            )
            seed.add(
                DocumentVersion(
                    id="v1",
                    user_id="u1",
                    kb_id="kb1",
                    document_id="doc1",
                    source="doc1.md",
                    version_no=1,
                    doc_hash="a" * 64,
                    status="pending_review",
                    chunks_json="[]",
                    sidecar_json="{}",
                )
            )
    finally:
        seed.close()

    monkeypatch.setattr(governance, "get_runtime_config", lambda: {"vector_store": {}})
    monkeypatch.setattr(
        TenantAwareFactory,
        "get_chroma_store_by_name",
        lambda collection_name, cfg: store,
    )
    monkeypatch.setattr(
        governance,
        "deserialize_chunks",
        lambda payload: _chunks("doc1.md", kb_id="kb1"),
    )
    monkeypatch.setattr(
        governance,
        "_apply_version_sidecar",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("sidecar failed")),
    )

    db = factory()
    try:
        record = db.get(DocumentRecord, "doc1")
        version = db.get(DocumentVersion, "v1")
        kb = {"id": "kb1", "collection_name": "kbcol", "owner_id": "u1"}
        monkeypatch.setattr(
            governance,
            "_editable_document",
            lambda session, user, record_id: (record, kb),
        )
        monkeypatch.setattr(
            governance,
            "get_document_version",
            lambda session, rec, vid: version,
        )
        user = SimpleNamespace(id="u1", role="admin", is_admin=True)
        with pytest.raises(RuntimeError, match="sidecar failed"):
            asyncio.run(
                governance.api_publish_document_version(
                    "doc1",
                    "v1",
                    governance.PublishBody(change_note=""),
                    current_user=user,
                    db=db,
                )
            )
        db.rollback()
        assert store.count() == 0
        db.expire_all()
        assert db.get(DocumentVersion, "v1").status == "pending_review"
        assert db.get(DocumentRecord, "doc1").current_version_id is None
    finally:
        db.close()
    engine.dispose()


def test_delete_kb_unified_removes_chunks_blobs_and_related_rows(tmp_path, monkeypatch):
    from src import kb_service
    from src.db.models import (
        ACLTemplate,
        DocumentAsset,
        DocumentTable,
        GovernanceReminder,
        KnowledgeBaseMember,
        KnowledgeGap,
        SourceConnector,
    )

    engine = _sqlite_engine(tmp_path)
    store = _store(engine)
    store.collection_name = "kbcol"
    factory = store.session_factory

    db = factory()
    try:
        with db.begin():
            db.add(
                KnowledgeBase(
                    id="kb1",
                    user_id="u1",
                    name="制度库",
                    description="",
                    collection_name="kbcol",
                    is_default=False,
                )
            )
            db.add(
                DocumentRecord(
                    id="doc1",
                    user_id="u1",
                    kb_id="kb1",
                    source="doc1.md",
                    title="D",
                    doc_status="active",
                    acl="*",
                    chunk_count=2,
                    file_ext=".md",
                )
            )
            db.add(
                DocumentVersion(
                    id="v1",
                    user_id="u1",
                    kb_id="kb1",
                    document_id="doc1",
                    source="doc1.md",
                    version_no=1,
                    doc_hash="b" * 64,
                    status="published",
                    chunks_json="[]",
                    sidecar_json="{}",
                )
            )
            db.add(
                DocumentTable(
                    id="t1",
                    user_id="u1",
                    kb_id="kb1",
                    document_id="doc1",
                    source="doc1.md",
                    table_id="table-1",
                )
            )
            db.add(
                DocumentAsset(
                    id="a1",
                    user_id="u1",
                    kb_id="kb1",
                    document_id="doc1",
                    source="doc1.md",
                    asset_key="img-1",
                )
            )
            db.add(
                GovernanceReminder(
                    id="r1",
                    user_id="u1",
                    kb_id="kb1",
                    document_id="doc1",
                    kind="review_due",
                    message="到期复核",
                )
            )
            db.add(
                KnowledgeBaseMember(id="m1", kb_id="kb1", user_id="u2", role="viewer")
            )
            db.add(
                KnowledgeGap(
                    id="g1",
                    user_id="u1",
                    kb_id="kb1",
                    query="缺资料的问题",
                )
            )
            db.add(
                SourceConnector(
                    id="c1",
                    user_id="u1",
                    kb_id="kb1",
                    kind="github",
                    name="repo",
                    config_ciphertext="encrypted",
                )
            )
            db.add(
                ACLTemplate(
                    id="acl1",
                    user_id="u1",
                    kb_id="kb1",
                    name="财务可见",
                    acl="finance",
                )
            )
            store.replace_chunks_for_sources(
                _chunks("doc1.md", kb_id="kb1"), ["doc1.md"], session=db
            )
            blob_id = store_pending_blob(
                db,
                user_id="u1",
                kb_id="kb1",
                source="doc1.md",
                original_name="doc1.md",
                content=b"original",
            )
            activate_blob(db, blob_id, document_id="doc1")
    finally:
        db.close()

    monkeypatch.setattr(
        kb_service.TenantAwareFactory,
        "get_chroma_store_by_name",
        lambda collection_name, cfg: store,
    )
    db = factory()
    try:
        result = kb_service.delete_kb(
            db,
            "u1",
            "kb1",
            {"vector_store": {"backend": "pgvector"}},
        )
    finally:
        db.close()

    assert result["collection_dropped"] is True
    assert store.count() == 0
    check = factory()
    try:
        for model in (
            KnowledgeBase,
            DocumentRecord,
            DocumentVersion,
            DocumentTable,
            DocumentAsset,
            GovernanceReminder,
            KnowledgeBaseMember,
            KnowledgeGap,
            SourceConnector,
            ACLTemplate,
            StoredDocumentBlob,
        ):
            assert check.query(model).count() == 0, model.__name__
        from sqlalchemy import text as _sa_text

        revisions = check.execute(
            _sa_text(
                "SELECT COUNT(*) FROM rag_collection_revisions "
                "WHERE collection_name = 'kbcol'"
            )
        ).scalar()
        assert int(revisions or 0) == 0
    finally:
        check.close()
    engine.dispose()


def test_runtime_profile_rejects_partial_redis_configuration(monkeypatch):
    from src.runtime_profile import deployment_profile, validate_runtime_profile

    _set_ha_env(monkeypatch)
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("RATE_LIMIT_STORAGE_URL", raising=False)
    cfg = {"vector_store": {}, "knowledge_graph": {}, "raw_storage": {}}
    profile = deployment_profile(cfg)
    assert profile["shared_cache"] is True
    assert profile["shared_rate_limit"] is False
    assert profile["shared_quota"] is False
    assert profile["topology"] == "single-node"
    assert any("Redis" in reason for reason in profile["reasons"])
    with pytest.raises(RuntimeError, match="高可用"):
        validate_runtime_profile(cfg)


def test_health_and_cleanup_paths_support_pgvector_without_chroma_client(tmp_path, monkeypatch):
    from sqlalchemy import text as _sa_text

    from api.routes import system
    from src.db.models import User

    engine = _sqlite_engine(tmp_path)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    active_store = PgVectorStore(
        engine=engine,
        session_factory=factory,
        collection_name="active_c",
        embedding_model=_Embedding(),
        allow_sqlite_compat=True,
    )
    orphan_store = PgVectorStore(
        engine=engine,
        session_factory=factory,
        collection_name="orphan_c",
        embedding_model=_Embedding(),
        allow_sqlite_compat=True,
    )
    active_store.add_chunks(_chunks("active.md"))
    orphan_store.add_chunks(_chunks("orphan.md"))
    seed = factory()
    try:
        with seed.begin():
            seed.add(User(id="u1", username="u1", email="u1@example.com"))
            seed.add(
                KnowledgeBase(
                    id="kb1",
                    user_id="u1",
                    name="活动库",
                    description="",
                    collection_name="active_c",
                    is_default=True,
                )
            )
    finally:
        seed.close()

    class _FakePgVectorStore:
        backend_name = "pgvector"

        def health_check(self, query_probe=True):
            return {
                "backend": "pgvector",
                "collections": 1,
                "chunks": 2,
                "query_probe": bool(query_probe),
                "transaction_mode": "sql_acid",
                "pgvector_version": "sqlite-compat",
                "shared": False,
            }

    fake_store = _FakePgVectorStore()
    monkeypatch.setattr(system, "get_vector_store", lambda: fake_store)
    monkeypatch.setattr(
        system,
        "get_runtime_config",
        lambda: {
            "vector_store": {"backend": "pgvector"},
            "knowledge_graph": {"backend": "postgres", "enabled": True},
            "llm": {},
        },
    )
    monkeypatch.setattr("src.db.database.engine", engine)
    monkeypatch.delenv("KG_BACKEND", raising=False)
    monkeypatch.delenv("KG_ENABLED", raising=False)

    assert system._vector_backend_name(fake_store) == "pgvector"
    assert system._vector_collection_names(fake_store) == ["active_c", "orphan_c"]

    preview = asyncio.run(
        system.maintenance_cleanup(
            dry_run=True,
            current_user=SimpleNamespace(id="u1"),
        )
    )
    assert preview["vector_backend"] == "pgvector"
    assert preview["orphaned_collections"] == 1
    assert preview["orphaned_collections_sample"] == ["orphan_c"]

    result = asyncio.run(
        system.maintenance_cleanup(
            dry_run=False,
            current_user=SimpleNamespace(id="u1"),
        )
    )
    assert result["removed_collections"] == 1
    verify = factory()
    try:
        orphan_rows = verify.execute(
            _sa_text(
                "SELECT COUNT(*) FROM rag_chunks WHERE collection_name = 'orphan_c'"
            )
        ).scalar()
        active_rows = verify.execute(
            _sa_text(
                "SELECT COUNT(*) FROM rag_chunks WHERE collection_name = 'active_c'"
            )
        ).scalar()
        orphan_revisions = verify.execute(
            _sa_text(
                "SELECT COUNT(*) FROM rag_collection_revisions "
                "WHERE collection_name = 'orphan_c'"
            )
        ).scalar()
    finally:
        verify.close()
    assert int(orphan_rows or 0) == 0
    assert int(orphan_revisions or 0) == 0
    assert int(active_rows or 0) == 2

    system._clear_readiness_cache()
    monkeypatch.setattr("src.rate_limit.rate_limit_health", lambda: {"status": "connected"})
    monkeypatch.setattr("src.ingest_jobs.worker_health", lambda: {"status": "not_required"})
    monkeypatch.setattr("src.tenant_quota.quota_health", lambda: {"fallback": False})
    monkeypatch.setattr("src.team_auth.team_mode", lambda: False)
    response = asyncio.run(system.readiness_check())
    payload = json.loads(response.body)
    assert payload["status"] == "ready"
    assert payload["checks"]["vector_store"] == "connected"
    assert payload["checks"]["vector_store_detail"]["backend"] == "pgvector"
    engine.dispose()


def test_build_from_collection_reads_only_active_shared_chunks(tmp_path, monkeypatch):
    import scripts.build_kg as build_kg

    engine = _sqlite_engine(tmp_path)
    store = _store(engine)
    factory = store.session_factory
    draft = [
        _Chunk(
            "草稿内容不应该进入图谱。",
            {
                "source": "draft.md",
                "title": "草稿",
                "kb_id": "kb1",
                "doc_status": "draft",
                "acl": "*",
                "chunk_index": 0,
            },
        )
    ]
    store.add_chunks(_chunks("doc1.md", kb_id="kb1"))
    store.add_chunks(draft)

    graph = PostgresGraphStore(
        tenant_id="u1",
        session_factory=factory,
        engine=engine,
        allow_sqlite_compat=True,
    )
    seen: list[dict] = []

    class _FakeExtractor:
        def __init__(self, **kwargs):
            pass

        def extract_from_chunks(self, chunks):
            seen.extend(chunks)
            return (
                [Entity(name="合同", type="Document")],
                [Relation(source="合同", target="审批", type="REQUIRES")],
                [],
            )

    monkeypatch.setattr(build_kg, "KGExtractor", _FakeExtractor)
    monkeypatch.setattr("src.db.database.SessionLocal", factory)

    summary = build_kg.build_from_collection(
        "unified_test",
        llm=object(),
        store=graph,
        kb_id="kb1",
    )
    assert {chunk["source_doc"] for chunk in seen} == {"doc1.md"}
    assert len(seen) == 2
    assert summary["documents"] == 1
    assert summary["chunks"] == 2
    # 关系端点“审批”会按现有 store 语义补建为实体。
    assert summary["entities"] == 2
    assert summary["relations"] == 1
    assert graph.get_entity("合同") is not None
    engine.dispose()


def test_persist_graph_rolls_back_entities_when_relation_write_fails(tmp_path, monkeypatch):
    from src.kg import persist_graph

    engine = _sqlite_engine(tmp_path, "kg-atomic.db")
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    store = PostgresGraphStore(
        tenant_id="u1",
        session_factory=factory,
        engine=engine,
        allow_sqlite_compat=True,
    )
    first = Entity(name="合同", type="Document")
    first_relation = Relation(source="合同", target="审批", type="REQUIRES")
    assert persist_graph(store, [first], [first_relation]) == (1, 1)

    def fail_relations(_relations, *, session=None):
        assert session is not None
        raise RuntimeError("relation write failed")

    monkeypatch.setattr(store, "upsert_relations", fail_relations)
    with pytest.raises(RuntimeError, match="relation write failed"):
        persist_graph(
            store,
            [Entity(name="尚未提交的实体", type="Concept")],
            [Relation(source="尚未提交的实体", target="另一个实体")],
        )
    assert store.count() == {"entities": 2, "relations": 1}
    assert store.get_entity("尚未提交的实体") is None
    engine.dispose()


def test_cli_shared_raw_payload_reader_preserves_exact_file_bytes(tmp_path):
    from scripts import ingest as ingest_script

    raw = tmp_path / "制度说明.md"
    raw.write_bytes("第一版\r\n原始字节".encode("utf-8"))
    docs = [
        SimpleNamespace(
            metadata={"source": "制度说明.md", "filepath": str(raw)}
        ),
        SimpleNamespace(
            metadata={"source": "制度说明.md", "filepath": str(raw)}
        ),
    ]
    payloads = ingest_script._read_shared_raw_payloads(
        docs, ["制度说明.md"]
    )
    assert payloads == {
        "制度说明.md": (
            "第一版\r\n原始字节".encode("utf-8"),
            "制度说明.md",
            "text/markdown",
        )
    }
    with pytest.raises(FileNotFoundError, match="missing.md"):
        ingest_script._read_shared_raw_payloads(
            docs, ["制度说明.md", "missing.md"]
        )


def test_ha_readiness_fails_closed_when_shared_redis_degrades(monkeypatch):
    from api.routes import system

    _set_ha_env(monkeypatch)
    engine = create_engine("sqlite://")

    class _ReadyVectorStore:
        backend_name = "pgvector"

        def health_check(self):
            return {"backend": "pgvector", "collections": 1, "chunks": 1}

    limiter = {"status": "degraded"}
    quota = {"fallback": False}
    monkeypatch.setattr("src.db.database.engine", engine)
    monkeypatch.setattr(system, "get_vector_store", lambda: _ReadyVectorStore())
    monkeypatch.setattr(
        system,
        "get_runtime_config",
        lambda: {
            "vector_store": {"backend": "pgvector"},
            "knowledge_graph": {"backend": "postgres", "enabled": True},
            "raw_storage": {"backend": "postgres"},
            "llm": {},
        },
    )
    monkeypatch.setattr("src.rate_limit.rate_limit_health", lambda: dict(limiter))
    monkeypatch.setattr("src.tenant_quota.quota_health", lambda: dict(quota))
    monkeypatch.setattr(
        "src.ingest_jobs.worker_health", lambda: {"status": "healthy"}
    )
    monkeypatch.setattr("src.team_auth.team_mode", lambda: False)

    def ready() -> tuple[int, dict]:
        system._clear_readiness_cache()
        response = asyncio.run(system.readiness_check())
        return response.status_code, json.loads(response.body)

    status, payload = ready()
    assert status == 503
    assert payload["checks"]["shared_ha"] is True

    limiter["status"] = "connected"
    quota["fallback"] = True
    status, _ = ready()
    assert status == 503

    quota["fallback"] = False
    status, payload = ready()
    assert status == 200
    assert payload["status"] == "ready"
    engine.dispose()


def test_governance_sync_uses_cluster_lock_and_skips_busy_replica(monkeypatch):
    from src import governance_service

    observed: list[str] = []

    class _ScalarResult:
        def scalar(self):
            return True

    class _PostgresSession:
        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        def execute(self, statement):
            observed.append(str(statement))
            return _ScalarResult()

    assert governance_service._try_acquire_governance_sync_lock(
        _PostgresSession()
    ) is True
    assert observed == [
        f"SELECT pg_try_advisory_xact_lock({governance_service._GOVERNANCE_SYNC_LOCK_ID})"
    ]

    events: list[str] = []

    class _Transaction:
        def __enter__(self):
            events.append("begin")
            return self

        def __exit__(self, *_args):
            events.append("exit")
            return False

    class _BusySession:
        def begin(self):
            return _Transaction()

        def close(self):
            events.append("close")

    monkeypatch.setattr("src.db.database.SessionLocal", lambda: _BusySession())
    monkeypatch.setattr(
        governance_service,
        "_try_acquire_governance_sync_lock",
        lambda _db: False,
    )
    result = governance_service.sync_governance_once({})
    assert result == {
        "documents": 0,
        "expired": 0,
        "reactivated": 0,
        "skipped": 1,
    }
    assert events == ["begin", "exit", "close"]
