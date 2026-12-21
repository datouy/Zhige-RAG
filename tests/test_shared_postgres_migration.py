from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import sessionmaker

import scripts.migrate_to_shared_postgres as migration_module
from scripts.migrate_to_shared_postgres import (
    REQUIRED_TARGET_TABLES,
    MigrationError,
    migrate_to_shared_postgres,
)
from src.db.models import (
    Base,
    DocumentRecord,
    FeedbackRecord,
    IngestJob,
    KGEntityRecord,
    KGRelationRecord,
    KnowledgeBase,
    User,
)
from src.kg.schema import Entity, Relation
from src.kg.store import SQLiteGraphStore
from src.vector_store_pgvector import PgVectorStore


USER_ID = "11111111-1111-1111-1111-111111111111"
KB_ID = "kb-main"
DOC_ID = "doc-main"
COLLECTION = "local_collection"


def _engine(path: Path):
    return create_engine(
        f"sqlite:///{path}",
        connect_args={"check_same_thread": False},
    )


def _target_engine(path: Path):
    engine = _engine(path)
    Base.metadata.create_all(engine)
    # rag_chunks is created by application/Alembic SQL rather than a model.
    PgVectorStore(engine=engine, allow_sqlite_compat=True)
    return engine


def _create_source(
    root: Path,
    *,
    include_chroma: bool = True,
    include_raw: bool = True,
    include_graph: bool = True,
    corrupt_graph: bool = False,
    queued_json_job: bool = False,
    queued_sql_job: bool = False,
):
    root.mkdir(parents=True, exist_ok=True)
    sqlite_path = root / "users.db"
    engine = _engine(sqlite_path)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    with Session() as db:
        db.add(
            User(
                id=USER_ID,
                username="local-admin",
                email="local@example.test",
                department="研发",
                role="admin",
                is_active=True,
                is_admin=True,
            )
        )
        db.add(
            KnowledgeBase(
                id=KB_ID,
                user_id=USER_ID,
                name="本地知识库",
                description="迁移测试",
                collection_name=COLLECTION,
                doc_count=1,
                chunk_count=3 if include_chroma else 0,
                is_default=True,
            )
        )
        db.add(
            DocumentRecord(
                id=DOC_ID,
                user_id=USER_ID,
                kb_id=KB_ID,
                source="制度手册.txt",
                title="制度手册",
                doc_status="active",
                acl="*",
                content_hash="a" * 64,
                chunk_count=3 if include_chroma else 0,
                index_status="indexed",
            )
        )
        db.add(
            FeedbackRecord(
                id="feedback-1",
                user_id=USER_ID,
                query="审批要多久",
                answer="需要两级审批",
                rating="helpful",
                resolved=True,
            )
        )
        db.add(
            IngestJob(
                id="sql-done",
                kind="ingest",
                label="SQL 任务",
                status="done" if not queued_sql_job else "queued",
                stage="done",
                progress=1.0,
                owner="local",
                meta_json="{}",
                result_json='{"ok":true}',
                created_at=100.0,
                updated_at=101.0,
            )
        )
        db.commit()

    raw_dir = root / "raw"
    raw_payload = b"\x00\xffPK\x03\x04-\xe5\x88\xb6\xe5\xba\xa6\xe6\x89\x8b\xe5\x86\x8c"
    if include_raw:
        raw_path = raw_dir / USER_ID[:8] / "制度手册.txt"
        raw_path.parent.mkdir(parents=True, exist_ok=True)
        raw_path.write_bytes(raw_payload)

    chroma_dir = root / "chroma_db"
    if include_chroma:
        import chromadb
        from chromadb.config import Settings

        client = chromadb.PersistentClient(
            path=str(chroma_dir),
            settings=Settings(anonymized_telemetry=False),
        )
        collection = client.create_collection(
            COLLECTION, metadata={"hnsw:space": "cosine"}
        )
        collection.add(
            ids=["chunk-a", "chunk-b", "chunk-c"],
            documents=[
                "合同审批需要两级负责人确认。",
                "审批通过后进入归档。",
                "年假申请由直属主管审批。",
            ],
            embeddings=[
                [0.125, 0.25, 0.5, 0.75],
                [0.2, 0.3, 0.4, 0.5],
                [0.9, 0.1, 0.2, 0.3],
            ],
            metadatas=[
                {
                    "source": "制度手册.txt",
                    "kb_id": KB_ID,
                    "chunk_index": 0,
                    "doc_status": "active",
                    "acl": "*",
                },
                {
                    "source": "制度手册.txt",
                    "kb_id": KB_ID,
                    "chunk_index": 1,
                    "doc_status": "active",
                    "acl": "*",
                },
                {
                    "source": "制度手册.txt",
                    "kb_id": KB_ID,
                    "chunk_index": 2,
                    "doc_status": "active",
                    "acl": "*",
                },
            ],
        )
        client.create_collection("empty_collection")

    graph_path = root / f"kg_{USER_ID}.db"
    if include_graph or corrupt_graph:
        store = SQLiteGraphStore(str(graph_path))
        store.upsert_entities(
            [
                Entity(
                    name="审批",
                    type="流程",
                    description="两级审批流程",
                    aliases=["审核"],
                    attributes={"level": 2},
                )
            ]
        )
        store.upsert_relations(
            [
                Relation(
                    source="审批",
                    target="归档",
                    type="进入",
                    description="审批完成后归档",
                    weight=0.8,
                    attributes={
                        "source_doc": "制度手册.txt",
                        "confidence": 0.9,
                        "chunk_id": "chunk-a",
                    },
                )
            ]
        )
        if corrupt_graph:
            with sqlite3.connect(graph_path) as connection:
                connection.execute("UPDATE relations SET attributes = 'not-json'")
                connection.commit()
        store.close()

    # The migration models a stopped local service: close pooled/local handles
    # before capturing the source-change fingerprint.
    engine.dispose()

    jobs_file = root / "ingest_jobs.json"
    jobs_file.write_text(
        json.dumps(
            {
                "json-done": {
                    "job_id": "json-done",
                    "kind": "reindex",
                    "label": "JSON 历史任务",
                    "meta": {"kb_id": KB_ID},
                    "status": "queued" if queued_json_job else "done",
                    "stage": "done",
                    "progress": 1.0,
                    "owner": "local",
                    "result": {"chunks": 3},
                    "error": None,
                    "created_at": 90.0,
                    "updated_at": 95.0,
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return {
        "sqlite": sqlite_path,
        "engine": engine,
        "raw_dir": raw_dir,
        "raw_payload": raw_payload,
        "chroma_dir": chroma_dir,
        "kg_dir": root,
        "jobs_file": jobs_file,
    }


def _counts(engine) -> dict[str, int]:
    with engine.connect() as connection:
        counts = {}
        for name in REQUIRED_TARGET_TABLES:
            if name in Base.metadata.tables:
                counts[name] = int(
                    connection.execute(
                        select(func.count()).select_from(Base.metadata.tables[name])
                    ).scalar_one()
                )
            else:
                counts[name] = int(
                    connection.execute(
                        text(f'SELECT COUNT(*) FROM "{name}"')
                    ).scalar_one()
                )
        return counts


def _run(source, target_engine, snapshot_dir: Path, **overrides):
    options = {
        "sqlite_path": source["sqlite"],
        "target_engine": target_engine,
        "allow_sqlite_compat": True,
        "snapshot_dir": snapshot_dir,
        "chroma_dir": source["chroma_dir"],
        "raw_dir": source["raw_dir"],
        "kg_dir": source["kg_dir"],
        "jobs_file": source["jobs_file"],
        "chroma_batch_size": 1,
        "strict": True,
    }
    options.update(overrides)
    return migrate_to_shared_postgres(**options)


def test_atomic_migration_preserves_relational_vectors_raw_bytes_graph_and_jobs(
    tmp_path,
):
    source = _create_source(tmp_path / "source")
    target_engine = _target_engine(tmp_path / "target.db")
    snapshots = tmp_path / "snapshots"

    report = _run(source, target_engine, snapshots)

    assert report["status"] == "migrated"
    assert report["target_rows_before"] == {}
    assert report["relational_rows"]["users"] == 1
    assert report["relational_rows"]["feedback_records"] == 1
    assert report["jobs"]["sql_terminal_rows"] == 1
    assert report["jobs"]["json_inserted"] == 1
    assert report["jobs"]["json_duplicates"] == 0
    assert report["chroma"]["chunks"] == 3
    assert report["chroma"]["dimensions"] == [4]

    with target_engine.connect() as connection:
        chunks = {
            row.id: row
            for row in connection.execute(
                text("SELECT * FROM rag_chunks WHERE collection_name = :name"),
                {"name": COLLECTION},
            )
        }
        assert set(chunks) == {"chunk-a", "chunk-b", "chunk-c"}
        first = chunks["chunk-a"]
        assert first.source == "制度手册.txt"
        assert first.chunk_index == 0
        assert json.loads(first.metadata)["kb_id"] == KB_ID
        assert json.loads(first.embedding_json) == pytest.approx(
            [0.125, 0.25, 0.5, 0.75]
        )
        assert "合同" in first.lexical_text
        assert first.embedding_dim == 4

        revisions = dict(
            connection.execute(
                text(
                    "SELECT collection_name, revision FROM rag_collection_revisions"
                )
            ).all()
        )
        assert revisions == {COLLECTION: 1, "empty_collection": 0}

        blob = connection.execute(
            text("SELECT * FROM stored_document_blobs")
        ).one()
        assert bytes(blob.content) == source["raw_payload"]
        assert blob.size_bytes == len(source["raw_payload"])
        assert blob.sha256 == hashlib.sha256(source["raw_payload"]).hexdigest()
        assert blob.status == "active"
        assert blob.document_id == DOC_ID

        entities = set(
            connection.execute(select(KGEntityRecord.name)).scalars()
        )
        assert {"审批", "归档"} <= entities
        relation = connection.execute(select(KGRelationRecord)).mappings().one()
        assert relation["tenant_id"] == USER_ID
        assert relation["relation_type"] == "进入"
        assert relation["source_doc"] == "制度手册.txt"
        assert relation["chunk_id"] == "chunk-a"
        assert relation["weight"] == pytest.approx(0.8)

        job_ids = set(connection.execute(select(IngestJob.id)).scalars())
        assert job_ids == {"sql-done", "json-done"}

    manifest = Path(report["manifest"])
    assert manifest.is_file()
    stored = json.loads(manifest.read_text(encoding="utf-8"))
    assert stored["status"] == "migrated"
    assert stored["source"]["sqlite_snapshot_sha256"] == hashlib.sha256(
        Path(stored["source"]["sqlite_snapshot"]).read_bytes()
    ).hexdigest()
    assert Path(report["chroma"]["snapshot"]).is_dir()
    assert report["raw_documents"]["skipped"] == []


def test_migration_rolls_back_every_store_when_late_graph_validation_fails(
    tmp_path,
):
    source = _create_source(tmp_path / "source", corrupt_graph=True)
    target_engine = _target_engine(tmp_path / "target.db")

    with pytest.raises(MigrationError, match="attributes"):
        _run(source, target_engine, tmp_path / "snapshots")

    assert set(_counts(target_engine).values()) == {0}
    assert not list((tmp_path / "snapshots").glob("migration-to-shared-postgres-*.json"))


def test_migration_rejects_nonempty_target_without_partial_writes(tmp_path):
    source = _create_source(
        tmp_path / "source",
        include_chroma=False,
        include_raw=False,
        include_graph=False,
    )
    target_engine = _target_engine(tmp_path / "target.db")
    Session = sessionmaker(bind=target_engine)
    with Session() as db:
        db.add(
            User(
                id="existing-user",
                username="existing",
                email="existing@example.test",
                department="已有",
                role="admin",
            )
        )
        db.commit()

    with pytest.raises(MigrationError, match="目标表已有数据"):
        _run(
            source,
            target_engine,
            tmp_path / "snapshots",
            strict=False,
        )

    counts = _counts(target_engine)
    assert counts["users"] == 1
    assert counts["document_records"] == 0
    assert counts["rag_chunks"] == 0
    assert counts["stored_document_blobs"] == 0


@pytest.mark.parametrize("where", ["json", "sql"])
def test_migration_rejects_unfinished_ingest_jobs(tmp_path, where):
    source = _create_source(
        tmp_path / "source",
        include_chroma=False,
        include_raw=False,
        include_graph=False,
        queued_json_job=where == "json",
        queued_sql_job=where == "sql",
    )
    target_engine = _target_engine(tmp_path / "target.db")

    with pytest.raises(MigrationError, match="未完成"):
        _run(source, target_engine, tmp_path / "snapshots", strict=False)

    assert set(_counts(target_engine).values()) == {0}


def test_strict_mode_rejects_missing_local_raw_file_and_non_strict_audits_it(
    tmp_path,
):
    source = _create_source(
        tmp_path / "source", include_chroma=False, include_graph=False
    )
    raw_file = source["raw_dir"] / USER_ID[:8] / "制度手册.txt"
    raw_file.unlink()
    target_engine = _target_engine(tmp_path / "target.db")

    with pytest.raises(MigrationError, match="严格模式拒绝跳过原文"):
        _run(source, target_engine, tmp_path / "snapshots-strict")
    assert set(_counts(target_engine).values()) == {0}

    report = _run(
        source,
        target_engine,
        tmp_path / "snapshots-lenient",
        strict=False,
    )
    assert report["raw_documents"]["blobs"] == 0
    assert report["raw_documents"]["skipped"][0]["reason"] == "missing_raw_file"
    assert _counts(target_engine)["stored_document_blobs"] == 0


def test_allow_nonempty_merges_only_nonconflicting_rows(tmp_path):
    source = _create_source(
        tmp_path / "source",
        include_chroma=False,
        include_raw=False,
        include_graph=False,
    )
    target_engine = _target_engine(tmp_path / "target.db")
    Session = sessionmaker(bind=target_engine)
    with Session() as db:
        db.add(
            User(
                id="existing-user",
                username="existing",
                email="existing@example.test",
                department="已有",
                role="admin",
            )
        )
        db.commit()

    report = _run(
        source,
        target_engine,
        tmp_path / "snapshots",
        allow_nonempty=True,
        strict=False,
    )

    assert report["target_rows_before"] == {"users": 1}
    assert report["target_rows_after"]["users"] == 2
    assert report["target_rows_after"]["document_records"] == 1
    assert report["target_rows_after"]["ingest_jobs"] == 2


def test_source_change_during_migration_rolls_back_target(tmp_path, monkeypatch):
    source = _create_source(tmp_path / "source")
    target_engine = _target_engine(tmp_path / "target.db")
    original = migration_module._migrate_graph_sources

    def mutate_jobs_after_chunks(target, graph_sources):
        source["jobs_file"].write_text("{}", encoding="utf-8")
        return original(target, graph_sources)

    monkeypatch.setattr(
        migration_module,
        "_migrate_graph_sources",
        mutate_jobs_after_chunks,
    )

    with pytest.raises(MigrationError, match="任务状态 JSON"):
        _run(source, target_engine, tmp_path / "snapshots")

    assert set(_counts(target_engine).values()) == {0}
