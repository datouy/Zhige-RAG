from __future__ import annotations

import json
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import src.ingest_job_store as job_store_module
from api.routes.chat import _register_documents, _save_upload_stream
from api.routes.chat import _ingest_queue_failure_http
from api.routes.documents import _materialize_raw_document, _raw_storage_keys_for_purge
from src.factories import TenantAwareFactory
from src.document_meta import enrich_file
from src.ingest_job_store import DatabaseJobStore
from src.ingest_jobs import IngestQueueFullError
from src.db.models import Base, DocumentRecord, IngestJob
from src.kg.cypher_guard import (
    CypherValidationError,
    validate_tenant_scoped_cypher,
)
from src.kg.schema import Entity, Relation
from src.kg.store import SQLiteGraphStore
from src.raw_storage import (
    RawObjectMissing,
    RawStorageError,
    S3RawStorage,
    build_raw_storage,
    merge_raw_storage_history,
)
from src.runtime_profile import deployment_profile
from src.vector_store import (
    ChromaStore,
    _backend_where,
    _metadata_matches,
    build_security_where,
    create_vector_store,
)
from src.vector_store_pgvector import (
    _distance_to_score,
    _restore_table_name,
    _where_to_sql,
)


def _where_contains_operator(value, operator: str) -> bool:
    if isinstance(value, dict):
        return operator in value or any(
            _where_contains_operator(item, operator) for item in value.values()
        )
    if isinstance(value, (list, tuple)):
        return any(_where_contains_operator(item, operator) for item in value)
    return False


def test_acl_set_semantics_cover_shared_groups_and_never_allow_drafts():
    where = build_security_where(acl_groups=["hr"])

    assert where is not None
    assert _metadata_matches(
        {"doc_status": "active", "acl": "hr,legal"}, where
    )
    assert _metadata_matches({"doc_status": "active", "acl": "*"}, where)
    assert not _metadata_matches(
        {"doc_status": "active", "acl": "finance,legal"}, where
    )
    assert not _metadata_matches({"doc_status": "draft", "acl": "hr"}, where)

    backend = _backend_where(where)
    assert backend == {"doc_status": "active"}
    assert not _where_contains_operator(backend, "$contains_any")


def test_chroma_acl_filter_overfetches_then_postfilters_results():
    class Embedding:
        def encode(self, texts, batch_size=1):
            del batch_size
            return np.ones((len(texts), 3), dtype=np.float32)

    class Collection:
        def __init__(self):
            self.kwargs = None

        def query(self, **kwargs):
            self.kwargs = kwargs
            return {
                "ids": [["private", "shared", "public"]],
                "documents": [["private", "shared", "public"]],
                "metadatas": [[
                    {"doc_status": "active", "acl": "finance"},
                    {"doc_status": "active", "acl": "hr,legal"},
                    {"doc_status": "active", "acl": "*"},
                ]],
                "distances": [[0.01, 0.02, 0.03]],
            }

    collection = Collection()
    store = object.__new__(ChromaStore)
    store.collection = collection
    store.embedding_model = Embedding()
    store.distance_fn = "cosine"
    store.hybrid_enabled = False
    store.hybrid_fetch_k = 20

    hits = store.query_batch(
        ["policy"],
        top_k=2,
        where=build_security_where(acl_groups=["hr"]),
        keyword_queries=["policy"],
    )[0]

    assert collection.kwargs["n_results"] == 40
    assert collection.kwargs["where"] == {"doc_status": "active"}
    assert [hit.id for hit in hits] == ["shared", "public"]


def test_pgvector_acl_translation_is_parameterized_and_fail_closed():
    where = build_security_where(acl_groups=["hr", "legal"])
    sql, params = _where_to_sql(where)

    assert "metadata->>'doc_status' = %s" in sql
    assert "string_to_array" in sql
    assert "&& %s" in sql
    assert "hr" not in sql
    assert ["hr", "legal"] in params

    with pytest.raises(ValueError, match="metadata 字段"):
        _where_to_sql({"x'); DROP TABLE chunks; --": "value"})
    assert _where_to_sql({"$or": []}) == ("FALSE", [])


def test_pgvector_metric_scores_and_restore_name_are_correct():
    assert _distance_to_score(-42.0, "ip") == 42.0
    assert _distance_to_score(3.0, "l2") == 0.25
    assert _distance_to_score(0.25, "cosine") == 0.75
    name = _restore_table_name("kb_" + "x" * 120)
    assert len(name.encode("utf-8")) <= 63


def test_pgvector_factory_passes_model_dimension_without_network_probe(monkeypatch):
    captured = {}

    def fake_create_vector_store(**kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.delenv("VECTOR_STORE_BACKEND", raising=False)
    monkeypatch.delenv("PGVECTOR_DSN", raising=False)
    monkeypatch.delenv("PGVECTOR_DIM", raising=False)
    monkeypatch.delenv("EMBEDDING_DIM", raising=False)
    monkeypatch.setattr("src.factories.create_vector_store", fake_create_vector_store)

    TenantAwareFactory._build_vector_store(
        "tenant_kb",
        SimpleNamespace(dim=384),
        {
            "vector_store": {
                "backend": "pgvector",
                "pgvector_dsn": "postgresql://example.invalid/db",
                "distance_fn": "l2",
            },
            "embedding": {"backend": "onnx"},
        },
    )

    assert captured["backend"] == "pgvector"
    assert captured["dim"] == 384
    assert captured["distance_fn"] == "l2"


def test_chroma_factory_drops_pgvector_only_dimension(monkeypatch):
    captured = {}

    class FakeChromaStore:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr("src.vector_store.ChromaStore", FakeChromaStore)
    store = create_vector_store(
        backend="chroma",
        collection_name="kb_test",
        dim=384,
    )

    assert isinstance(store, FakeChromaStore)
    assert "dim" not in captured
    assert captured["collection_name"] == "kb_test"


def test_runtime_profile_only_reports_ha_for_all_shared_storage(monkeypatch):
    monkeypatch.setenv("VECTOR_STORE_BACKEND", "pgvector")
    monkeypatch.setenv("KG_BACKEND", "neo4j")
    monkeypatch.setenv("INGEST_JOB_BACKEND", "database")
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@postgres/zhige")
    monkeypatch.setenv("RAW_STORAGE_MODE", "shared-filesystem")
    monkeypatch.setenv("REDIS_URL", "redis://redis:6379/0")
    monkeypatch.setenv("RATE_LIMIT_STORAGE_URL", "redis://redis:6379/0")
    monkeypatch.setenv("CACHE_STORAGE_URL", "redis://redis:6379/0")

    profile = deployment_profile({})

    assert profile["topology"] == "shared-storage"
    assert profile["ha_supported"] is True
    assert profile["rolling_upgrade_supported"] is True
    assert profile["raw_storage_shared"] is True
    assert profile["redis_shared"] is True

    monkeypatch.delenv("RAW_STORAGE_MODE")
    local_raw = deployment_profile({})
    assert local_raw["ha_supported"] is False
    assert "RAW_STORAGE_MODE=shared-filesystem|s3" in local_raw["unmet_ha_requirements"]


def test_runtime_profile_accepts_s3_only_with_a_configured_bucket(monkeypatch):
    monkeypatch.setenv("VECTOR_STORE_BACKEND", "pgvector")
    monkeypatch.setenv("KG_BACKEND", "neo4j")
    monkeypatch.setenv("INGEST_JOB_BACKEND", "database")
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@postgres/zhige")
    monkeypatch.setenv("RAW_STORAGE_MODE", "s3")
    monkeypatch.delenv("RAW_STORAGE_S3_BUCKET", raising=False)
    monkeypatch.setenv("REDIS_URL", "redis://redis:6379/0")
    monkeypatch.setenv("RATE_LIMIT_STORAGE_URL", "redis://redis:6379/0")
    monkeypatch.setenv("CACHE_STORAGE_URL", "redis://redis:6379/0")

    missing_bucket = deployment_profile({})
    assert missing_bucket["object_storage_supported"] is True
    assert missing_bucket["raw_storage_object_storage"] is False
    assert missing_bucket["ha_supported"] is False

    monkeypatch.setenv("RAW_STORAGE_S3_BUCKET", "zhige-raw")
    configured = deployment_profile({})
    assert configured["raw_storage_object_storage"] is True
    assert configured["raw_storage_shared"] is True
    assert configured["ha_supported"] is True


class _FakeS3Error(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class _FakeS3Client:
    def __init__(self):
        self.objects: dict[tuple[str, str], bytes] = {}
        self.deleted: list[tuple[str, str]] = []

    def upload_file(self, filename, bucket, key):
        self.objects[(bucket, key)] = Path(filename).read_bytes()

    def download_file(self, bucket, key, filename):
        try:
            payload = self.objects[(bucket, key)]
        except KeyError as exc:
            raise _FakeS3Error("NoSuchKey") from exc
        Path(filename).write_bytes(payload)

    def head_object(self, *, Bucket, Key):
        if (Bucket, Key) not in self.objects:
            raise _FakeS3Error("NoSuchKey")
        return {"ContentLength": len(self.objects[(Bucket, Key)])}

    def delete_object(self, *, Bucket, Key):
        self.objects.pop((Bucket, Key), None)
        self.deleted.append((Bucket, Key))


def test_s3_raw_storage_roundtrips_and_cleans_staging_files(tmp_path, monkeypatch):
    client = _FakeS3Client()
    staging = tmp_path / "staging"
    storage = S3RawStorage(
        bucket="zhige-raw",
        prefix="uploads",
        staging_root=staging,
        client=client,
    )
    key = storage.key_for("ffffffff-user", "tenant-kb", "制度.pdf")
    assert key == "uploads/ffffffff-user/tenant-kb/制度.pdf"

    storage.save_upload(
        SimpleNamespace(file=BytesIO(b"raw-policy")),
        key,
        max_bytes=1024,
    )
    assert client.objects[("zhige-raw", key)] == b"raw-policy"
    assert list(staging.glob("upload-*")) == []

    materialized = storage.materialize(key)
    assert materialized.temporary is True
    assert materialized.path.read_bytes() == b"raw-policy"
    storage.cleanup(materialized)
    assert not materialized.path.exists()

    assert storage.delete(key) is True
    assert storage.delete(key) is False
    with pytest.raises(RawObjectMissing):
        storage.materialize(key)

    monkeypatch.setenv("RAW_STORAGE_MODE", "s3")
    monkeypatch.setenv("RAW_STORAGE_S3_BUCKET", "zhige-raw")
    built = build_raw_storage({}, client=client)
    assert isinstance(built, S3RawStorage)


def test_same_filename_uploads_use_distinct_immutable_object_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("RAW_STORAGE_MODE", "local")
    storage = build_raw_storage({"paths": {"raw_docs": str(tmp_path / "raw")}})

    first_key = storage.key_for("user-1", "kb-1", "policy.pdf", unique=True)
    second_key = storage.key_for("user-1", "kb-1", "policy.pdf", unique=True)
    assert first_key != second_key
    assert first_key.endswith(".pdf")
    assert second_key.endswith(".pdf")

    storage.save_upload(
        SimpleNamespace(file=BytesIO(b"first upload")),
        first_key,
        max_bytes=1024,
    )
    storage.save_upload(
        SimpleNamespace(file=BytesIO(b"second upload")),
        second_key,
        max_bytes=1024,
    )
    assert storage.materialize(first_key).path.read_bytes() == b"first upload"
    assert storage.materialize(second_key).path.read_bytes() == b"second upload"

    s3 = S3RawStorage(bucket="bucket", client=_FakeS3Client())
    assert s3.key_for("user-1", "kb-1", "policy.pdf", unique=True) != s3.key_for(
        "user-1", "kb-1", "policy.pdf", unique=True
    )
    with pytest.raises(RawStorageError, match="文件名不合法"):
        storage.key_for("user-1", "kb-1", "../escape.pdf", unique=True)


def test_immutable_storage_name_does_not_leak_into_document_title(tmp_path):
    path = tmp_path / "same-policy-0123456789abcdef.txt"
    path.write_text("住宿标准为每晚四百五十元。", encoding="utf-8")

    docs = enrich_file(path, fallback_title="same-policy")

    assert docs
    assert docs[0].metadata["title"] == "same-policy"


def test_ingest_queue_saturation_maps_to_retryable_http_429():
    error = _ingest_queue_failure_http(IngestQueueFullError("queue full"))

    assert error is not None
    assert error.status_code == 429
    assert error.headers == {
        "Retry-After": "5",
        "X-Zhige-Error-Code": "ingest_capacity_exhausted",
    }
    assert _ingest_queue_failure_http(RuntimeError("unrelated")) is None


def test_document_storage_resolution_uses_persisted_key_then_legacy_path(
    tmp_path, monkeypatch
):
    raw_root = tmp_path / "raw"
    cfg = {"paths": {"raw_docs": str(raw_root)}}
    monkeypatch.setenv("RAW_STORAGE_MODE", "local")
    storage = build_raw_storage(cfg)
    key = storage.key_for("ffffffff-user", "kb-1", "policy.txt")
    storage.save_upload(
        SimpleNamespace(file=BytesIO(b"new-layout")),
        key,
        max_bytes=1024,
    )
    record = SimpleNamespace(
        user_id="ffffffff-user",
        source="policy.txt",
        raw_storage_key=key,
    )
    resolved_storage, materialized, resolved_key = _materialize_raw_document(
        cfg, record, kb_id="kb-1"
    )
    assert resolved_storage is not None
    assert resolved_key == key
    assert materialized.temporary is False
    assert materialized.path.read_bytes() == b"new-layout"

    old_path = raw_root / "ffffffff" / "legacy.txt"
    old_path.parent.mkdir(parents=True, exist_ok=True)
    old_path.write_bytes(b"legacy-layout")
    legacy_record = SimpleNamespace(
        user_id="ffffffff-user",
        source="legacy.txt",
        raw_storage_key=None,
    )
    _, legacy, legacy_key = _materialize_raw_document(
        cfg, legacy_record, kb_id="kb-1"
    )
    assert legacy_key == ""
    assert legacy.path == old_path.resolve()
    assert legacy.temporary is False


def test_document_registration_persists_raw_storage_key(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'documents.db'}")
    sessions = sessionmaker(bind=engine)
    Base.metadata.create_all(engine)
    chunk = SimpleNamespace(
        text="制度正文",
        metadata={
            "source": "policy.pdf",
            "filepath": "raw://uploads/ffffffff/kb-1/policy.pdf",
            "kb_id": "kb-1",
            "ext": ".pdf",
            "doc_status": "active",
            "acl": "*",
        },
    )
    try:
        with sessions.begin() as db:
            records = _register_documents(db, "ffffffff-user", [chunk], {})
            assert records["policy.pdf"].raw_storage_key == (
                "uploads/ffffffff/kb-1/policy.pdf"
            )
            assert records["policy.pdf"].superseded_raw_storage_keys_json == "[]"
        with sessions() as db:
            record = db.query(DocumentRecord).one()
            assert record.raw_storage_key == "uploads/ffffffff/kb-1/policy.pdf"

        replacement = SimpleNamespace(
            text="制度正文",
            metadata={
                "source": "policy.pdf",
                "filepath": "raw://uploads/ffffffff/kb-1/policy-new.pdf",
                "kb_id": "kb-1",
                "ext": ".pdf",
                "doc_status": "active",
                "acl": "*",
            },
        )
        with sessions.begin() as db:
            replaced = _register_documents(db, "ffffffff-user", [replacement], {})
            assert replaced["policy.pdf"].raw_storage_key == (
                "uploads/ffffffff/kb-1/policy-new.pdf"
            )
            assert json.loads(
                replaced["policy.pdf"].superseded_raw_storage_keys_json
            ) == ["uploads/ffffffff/kb-1/policy.pdf"]
    finally:
        engine.dispose()


def test_unchanged_reupload_updates_raw_key_and_purge_tracks_both(tmp_path, monkeypatch):
    import api.routes.chat as chat_routes

    engine = create_engine(f"sqlite:///{tmp_path / 'unchanged.db'}")
    sessions = sessionmaker(bind=engine)
    Base.metadata.create_all(engine)
    monkeypatch.setattr(chat_routes, "SessionLocal", sessions)
    old_key = "user/kb/policy-old.txt"
    new_key = "user/kb/policy-new.txt"
    try:
        with sessions.begin() as db:
            db.add(
                DocumentRecord(
                    user_id="user-1",
                    kb_id="kb-1",
                    source="policy.txt",
                    raw_storage_key=old_key,
                    superseded_raw_storage_keys_json="[]",
                    chunk_count=1,
                )
            )
        chunk = SimpleNamespace(
            text="same content",
            metadata={
                "source": "policy.txt",
                "filepath": f"raw://{new_key}",
                "kb_id": "kb-1",
            },
        )

        chat_routes._refresh_unchanged_raw_storage_keys(
            "user-1",
            "kb-1",
            [chunk],
            changed_sources=set(),
        )

        with sessions() as db:
            record = db.query(DocumentRecord).one()
            assert record.raw_storage_key == new_key
            assert _raw_storage_keys_for_purge(record, "") == [new_key, old_key]
    finally:
        engine.dispose()


def test_raw_storage_history_is_bounded_deduplicated_and_excludes_current():
    merged = merge_raw_storage_history(
        json.dumps(["old-a", "old-b", "old-a"]),
        "old-b",
        "current",
        limit=3,
    )
    assert json.loads(merged) == ["old-a", "old-b"]
    assert merge_raw_storage_history("[not-json", None, "current") == "[]"


def test_database_job_mode_on_sqlite_does_not_claim_ha(monkeypatch):
    monkeypatch.setenv("VECTOR_STORE_BACKEND", "pgvector")
    monkeypatch.setenv("KG_BACKEND", "neo4j")
    monkeypatch.setenv("INGEST_JOB_BACKEND", "database")
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("RAW_STORAGE_MODE", "shared-filesystem")
    monkeypatch.setenv("REDIS_URL", "redis://redis:6379/0")
    monkeypatch.setenv("RATE_LIMIT_STORAGE_URL", "redis://redis:6379/0")
    monkeypatch.setenv("CACHE_STORAGE_URL", "redis://redis:6379/0")

    profile = deployment_profile({})

    assert profile["task_state_backend"] == "database"
    assert profile["task_database_shared"] is False
    assert profile["ha_supported"] is False


def test_database_jobs_do_not_consume_retries_while_queued_and_lease_can_renew(
    tmp_path, monkeypatch
):
    engine = create_engine(f"sqlite:///{tmp_path / 'leases.db'}")
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(job_store_module, "engine", engine)
    monkeypatch.setattr(job_store_module, "SessionLocal", sessions)
    store = DatabaseJobStore(max_pending=10, max_pending_per_tenant=10, stale_seconds=60)
    old = datetime.utcnow() - timedelta(hours=2)
    try:
        store.create_job(
            {
                "job_id": "queued-stale",
                "kind": "file",
                "label": "queued.txt",
                "meta": {"tenant_id": "t1"},
                "max_retries": 0,
                "created_at": old.timestamp(),
                "updated_at": old.timestamp(),
            },
            tenant_id="t1",
        )
        with sessions.begin() as db:
            db.get(IngestJob, "queued-stale").updated_at = old
        claimed = store.claim_next("worker-1", 0)
        assert claimed and claimed["job_id"] == "queued-stale"
        assert claimed["retry_count"] == 0

        with sessions.begin() as db:
            db.get(IngestJob, "queued-stale").updated_at = old
        assert store.touch_job("queued-stale", "wrong-worker") is False
        assert store.touch_job("queued-stale", "worker-1") is True
        renewed = store.get_job("queued-stale")
        assert renewed and renewed["updated_at"] > claimed["updated_at"]

        with sessions.begin() as db:
            db.get(IngestJob, "queued-stale").updated_at = old
        assert store.claim_next("worker-2", 0) is None
        dead = store.get_job("queued-stale")
        assert dead and dead["status"] == "dead_letter"
    finally:
        engine.dispose()


def test_sqlite_concurrent_workers_claim_each_job_at_most_once(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'claim.db'}",
        connect_args={"timeout": 5},
    )
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(job_store_module, "engine", engine)
    monkeypatch.setattr(job_store_module, "SessionLocal", sessions)
    store = DatabaseJobStore(max_pending=100, max_pending_per_tenant=100, stale_seconds=60)
    for index in range(20):
        store.create_job(
            {
                "job_id": f"job-{index}",
                "kind": "file",
                "label": f"{index}.txt",
                "meta": {},
                "max_retries": 2,
            },
            tenant_id="tenant-1",
        )

    barrier = threading.Barrier(5)
    lock = threading.Lock()
    claimed: list[str] = []

    def worker(index: int) -> None:
        barrier.wait()
        for _ in range(10):
            job = store.claim_next(f"worker-{index}", 0)
            if job:
                with lock:
                    claimed.append(job["job_id"])

    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(worker, index) for index in range(4)]
            barrier.wait()
            for future in futures:
                future.result()
        assert len(claimed) == 20
        assert len(set(claimed)) == 20
    finally:
        engine.dispose()


def test_database_job_terminal_update_requires_current_lease(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'owner.db'}")
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(job_store_module, "engine", engine)
    monkeypatch.setattr(job_store_module, "SessionLocal", sessions)
    store = DatabaseJobStore(max_pending=10, max_pending_per_tenant=10, stale_seconds=60)
    try:
        store.create_job(
            {"job_id": "owned", "kind": "file", "label": "a", "meta": {}},
            tenant_id="tenant-1",
        )
        claimed = store.claim_next("worker-a", 0)
        assert claimed and claimed["owner"] == "worker-a"
        assert store.update_job(
            "owned",
            expected_owner="worker-b",
            status="done",
        ) is False
        assert store.fail_job(
            "owned",
            "late failure",
            retryable=True,
            retry_backoff_seconds=0,
            expected_owner="worker-b",
        )["status"] == "lease_lost"
        assert store.get_job("owned")["status"] == "running"
    finally:
        engine.dispose()


def test_database_job_roundtrips_json_and_utc_timestamps(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'roundtrip.db'}")
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(job_store_module, "engine", engine)
    monkeypatch.setattr(job_store_module, "SessionLocal", sessions)
    store = DatabaseJobStore(max_pending=10, max_pending_per_tenant=10, stale_seconds=60)
    before = time.time()
    try:
        store.create_job(
            {
                "job_id": "roundtrip",
                "kind": "file",
                "label": "roundtrip.pdf",
                "meta": {"tenant_id": "t1", "nested": {"page_count": 12}},
                "max_retries": 2,
            },
            tenant_id="t1",
        )
        created = store.get_job("roundtrip")
        assert created is not None
        assert created["meta"] == {
            "tenant_id": "t1",
            "nested": {"page_count": 12},
        }
        assert before - 5 <= created["created_at"] <= time.time() + 5
        assert store.claim_next("worker-1", 0)["job_id"] == "roundtrip"
        assert store.update_job(
            "roundtrip",
            expected_owner="worker-1",
            status="done",
            stage="done",
            progress=1.0,
            result={"chunks": 42, "status": "published"},
        )
        completed = store.get_job("roundtrip")
        assert completed is not None
        assert completed["result"] == {"chunks": 42, "status": "published"}
        assert completed["progress"] == 1.0
    finally:
        engine.dispose()


def test_database_job_retry_backoff_and_heartbeat_are_shared(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'backoff.db'}")
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(job_store_module, "engine", engine)
    monkeypatch.setattr(job_store_module, "SessionLocal", sessions)
    store = DatabaseJobStore(max_pending=10, max_pending_per_tenant=10, stale_seconds=60)
    try:
        store.create_job(
            {
                "job_id": "retryable",
                "kind": "file",
                "label": "retryable.pdf",
                "meta": {},
                "max_retries": 2,
            },
            tenant_id="t1",
        )
        claimed = store.claim_next("worker-1", 0)
        assert claimed and claimed["job_id"] == "retryable"
        failed = store.fail_job(
            "retryable",
            "temporary parser failure",
            retryable=True,
            retry_backoff_seconds=60,
            expected_owner="worker-1",
        )
        assert failed["status"] == "queued"
        assert failed["stage"] == "retrying"
        assert failed["retry_count"] == 1
        assert failed["available_at"] >= time.time() + 50
        assert store.claim_next("worker-2", 0) is None
        delayed = store.get_job("retryable")
        assert delayed["status"] == "queued"
        assert delayed["stage"] == "retrying"

        store.write_worker_heartbeat("worker-a")
        second_store = DatabaseJobStore(
            max_pending=10,
            max_pending_per_tenant=10,
            stale_seconds=60,
        )
        assert second_store.worker_health(max_age_seconds=30)["status"] == "healthy"
    finally:
        engine.dispose()


def test_stale_running_job_is_requeued_with_backoff(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'stale-backoff.db'}")
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(job_store_module, "engine", engine)
    monkeypatch.setattr(job_store_module, "SessionLocal", sessions)
    store = DatabaseJobStore(
        max_pending=10,
        max_pending_per_tenant=10,
        stale_seconds=60,
        retry_backoff_seconds=60,
    )
    try:
        store.create_job(
            {
                "job_id": "stale-retry",
                "kind": "file",
                "label": "stale.pdf",
                "meta": {},
                "max_retries": 1,
            },
            tenant_id="t1",
        )
        assert store.claim_next("worker-1", 60)["job_id"] == "stale-retry"
        old = datetime.utcnow() - timedelta(hours=2)
        with sessions.begin() as db:
            db.get(IngestJob, "stale-retry").updated_at = old
        assert store.claim_next("worker-2", 60) is None
        recovered = store.get_job("stale-retry")
        assert recovered["status"] == "queued"
        assert recovered["stage"] == "retrying"
        assert recovered["retry_count"] == 1
        assert recovered["available_at"] >= time.time() + 50
    finally:
        engine.dispose()


def test_sqlite_concurrent_tenant_quota_admits_only_one_job(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'quota.db'}",
        connect_args={"timeout": 5},
    )
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(job_store_module, "engine", engine)
    monkeypatch.setattr(job_store_module, "SessionLocal", sessions)
    store = DatabaseJobStore(max_pending=100, max_pending_per_tenant=1, stale_seconds=60)
    store.get_job("schema-probe")
    barrier = threading.Barrier(5)
    results: list[str] = []
    results_lock = threading.Lock()

    def create(index: int) -> None:
        barrier.wait()
        try:
            store.create_job(
                {
                    "job_id": f"tenant-job-{index}",
                    "kind": "file",
                    "label": f"{index}.pdf",
                    "meta": {"tenant_id": "tenant-1"},
                    "max_retries": 1,
                },
                tenant_id="tenant-1",
            )
            outcome = "created"
        except RuntimeError as exc:
            outcome = str(exc)
        with results_lock:
            results.append(outcome)

    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(create, index) for index in range(4)]
            barrier.wait()
            for future in futures:
                future.result()
        assert results.count("created") == 1
        assert results.count("ingest_tenant_queue_full") == 3
        assert store.stats("tenant-1")["pending"] == 1
    finally:
        engine.dispose()


def test_streamed_upload_limit_preserves_existing_file_and_removes_partial(tmp_path):
    destination = tmp_path / "policy.pdf"
    destination.write_bytes(b"previous-good-version")
    upload = SimpleNamespace(file=BytesIO(b"x" * (1024 * 1024 + 1)))

    with pytest.raises(HTTPException) as caught:
        _save_upload_stream(upload, destination, max_bytes=1024 * 1024)

    assert caught.value.status_code == 413
    assert destination.read_bytes() == b"previous-good-version"
    assert list(tmp_path.glob(".policy.pdf.*.part")) == []


def test_sqlite_graph_lists_entities_and_relations_through_unified_interface(tmp_path):
    store = SQLiteGraphStore(str(tmp_path / "graph.db"))
    try:
        store.upsert_entities(
            [
                Entity(name="HR", type="Department", description="人力"),
                Entity(name="Policy", type="Document", description="制度"),
                Entity(name="Legal", type="Department", description="法务"),
            ]
        )
        store.upsert_relations(
            [
                Relation(source="HR", target="Policy", type="OWNS"),
                Relation(source="Legal", target="Policy", type="REVIEWS"),
            ]
        )
        assert [item.name for item in store.list_entities(type_name="Department")] == [
            "HR",
            "Legal",
        ]
        relations = store.list_relations(target="Policy", type_name="OWNS")
        assert [(item.source, item.target, item.type) for item in relations] == [
            ("HR", "Policy", "OWNS")
        ]
    finally:
        store.close()


def test_neo4j_query_guard_requires_current_tenant_labels():
    entity_label = "Entity_abc123"
    relation_label = "RELATION_abc123"
    assert validate_tenant_scoped_cypher(
        f"MATCH (a:{entity_label})-[r:{relation_label}]->(b:{entity_label}) RETURN a,b",
        entity_label=entity_label,
        relation_label=relation_label,
    )
    with pytest.raises(CypherValidationError, match="current tenant"):
        validate_tenant_scoped_cypher(
            "MATCH (n) RETURN n",
            entity_label=entity_label,
            relation_label=relation_label,
        )
    with pytest.raises(CypherValidationError, match="relationship"):
        validate_tenant_scoped_cypher(
            f"MATCH (a:{entity_label})-[r:OTHER]->(b:{entity_label}) RETURN a,b",
            entity_label=entity_label,
            relation_label=relation_label,
        )
