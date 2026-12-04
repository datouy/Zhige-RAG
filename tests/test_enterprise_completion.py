from __future__ import annotations

import io
import json
import time
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.datastructures import UploadFile
from starlette.testclient import TestClient

from api.middleware import PublicShareCORSMiddleware
import src.ingest_jobs as ingest_jobs
import src.ingest_worker as ingest_worker
from api.routes import chat as chat_routes
from api.routes import shares
from src.extensions import register_connector, register_llm_provider
from src.ingest_checkpoint import (
    CheckpointError,
    build_checkpoint,
    checkpoint_chunks,
    decode_chunks,
    encode_chunks,
)
from src.llm_provider import create_llm
from src.text_splitter import Chunk
from src.text_splitter import ChineseTextSplitter
from src.workflow_service import (
    WorkflowValidationError,
    execute_workflow,
    validate_workflow,
)


def test_checkpoint_round_trip_and_corruption_detection():
    chunks = [
        Chunk(
            text="制度正文一" * 200,
            index=0,
            metadata={"source": "policy.md", "kb_id": "kb-1", "acl": "*"},
        ),
        Chunk(text="第二段", index=1, metadata={"source": "policy.md"}),
    ]
    archive = encode_chunks(chunks)
    restored = decode_chunks(archive)
    assert [item.text for item in restored] == [item.text for item in chunks]
    checkpoint = build_checkpoint(
        stage="chunked", chunks=chunks, data_report={"docs": 1}, docs=1
    )
    assert checkpoint["chunk_count"] == 2
    assert checkpoint_chunks(checkpoint)[1].metadata["source"] == "policy.md"
    with pytest.raises(CheckpointError):
        decode_chunks("not-valid-base64")


def test_json_job_checkpoint_is_available_to_worker_but_hidden_from_api(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("RAG_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("INGEST_JOB_BACKEND", "json")
    monkeypatch.setattr(ingest_jobs, "_STATE_LOCK", None)
    monkeypatch.setattr(ingest_jobs, "_JOB_STORE", None)
    with ingest_jobs._JOBS_LOCK:
        ingest_jobs._JOBS.clear()
    job_id = ingest_jobs.create_job(
        "file", "policy.md", {"user_id": "u1", "kb_id": "kb1"}
    )
    checkpoint = build_checkpoint(
        stage="chunked",
        chunks=[Chunk("secret body", 0, {"source": "policy.md"})],
        data_report={},
        docs=1,
    )
    assert ingest_jobs.update_job(
        job_id,
        expected_owner=ingest_jobs._OWNER_ID,
        checkpoint=checkpoint,
    )
    public = ingest_jobs.get_job(job_id)
    assert public is not None
    assert "checkpoint" not in public
    assert public["checkpoint_stage"] == "chunked"
    claimed = ingest_jobs.claim_next_job("worker-test")
    assert claimed is not None
    assert claimed["checkpoint"]["chunks_archive"] == checkpoint["chunks_archive"]


def _mock_ingest_runtime(monkeypatch):
    monkeypatch.setattr(ingest_worker, "_runtime", lambda: {"document_loader": {}})
    monkeypatch.setattr(
        ingest_worker,
        "_store_for",
        lambda job, cfg: (
            {"id": "kb1", "owner_id": "u1", "collection_name": "col"},
            object(),
        ),
    )
    monkeypatch.setattr(ingest_worker, "update_job", lambda *args, **kwargs: True)
    monkeypatch.setattr(chat_routes, "_maybe_trigger_kg_build", lambda *args: None)
    monkeypatch.setattr(
        chat_routes,
        "_replace_changed_sources",
        lambda **kwargs: (2, {"scanned": 1, "changed": 1, "unchanged": 0}),
    )
    import api.deps

    monkeypatch.setattr(
        api.deps,
        "get_runtime_pipeline",
        lambda **kwargs: (_ for _ in ()).throw(RuntimeError("cache unavailable")),
    )


def test_worker_resumes_chunked_checkpoint_without_reparsing(monkeypatch):
    _mock_ingest_runtime(monkeypatch)
    checkpoint = build_checkpoint(
        stage="chunked",
        chunks=[Chunk("parsed text", 0, {"source": "policy.md", "kb_id": "kb1"})],
        data_report={"docs": 1},
        docs=1,
    )
    job = {
        "job_id": "job-1",
        "kind": "file",
        "meta": {
            "kb_id": "kb1",
            "collection_name": "col",
            "owner_id": "u1",
            "source_name": "policy.md",
            "path": "missing-after-checkpoint.pdf",
        },
        "checkpoint": checkpoint,
    }
    result = ingest_worker._ingest_file(job, lambda *_: None)
    assert result["chunks"] == 1
    assert result["ingested"] == 2


def test_worker_skips_upsert_after_upserted_checkpoint(monkeypatch):
    _mock_ingest_runtime(monkeypatch)
    monkeypatch.setattr(
        chat_routes,
        "_replace_changed_sources",
        lambda **kwargs: (_ for _ in ()).throw(AssertionError("upsert repeated")),
    )
    checkpoint = build_checkpoint(
        stage="upserted",
        chunks=[Chunk("stored text", 0, {"source": "policy.md", "kb_id": "kb1"})],
        data_report={"docs": 1},
        docs=1,
        result={"filename": "policy.md", "chunks": 1, "ingested": 1},
    )
    job = {
        "job_id": "job-2",
        "kind": "file",
        "meta": {
            "kb_id": "kb1",
            "collection_name": "col",
            "owner_id": "u1",
            "source_name": "policy.md",
        },
        "checkpoint": checkpoint,
    }
    result = ingest_worker._ingest_file(job, lambda *_: None)
    assert result["ingested"] == 1


def test_lost_lease_blocks_reporter(monkeypatch):
    monkeypatch.setattr(ingest_worker, "update_job", lambda *args, **kwargs: False)
    with pytest.raises(ingest_worker.LeaseLostError):
        ingest_worker._reporter("job-3")(0.5, "upsert")


class _Pipeline:
    def retrieve(self, query, top_k=None, allowed_groups=None):
        assert query == "问题"
        assert allowed_groups == ["*"]
        return [SimpleNamespace(id="c1", text="依据", score=0.9, metadata={})]

    def answer(self, query, top_k=None, user_id=None, allowed_groups=None):
        assert query == "问题"
        return SimpleNamespace(
            answer="回答 [1]",
            sources=[{"title": "资料", "source": "policy.md"}],
            verification={"ok": True},
        )


def test_workflow_validation_and_execution():
    definition = {
        "nodes": [
            {"id": "in", "type": "input", "config": {}},
            {"id": "answer", "type": "answer", "config": {"query": "{{input}}"}},
            {"id": "out", "type": "output", "config": {}},
        ],
        "edges": [
            {"source": "in", "target": "answer"},
            {"source": "answer", "target": "out"},
        ],
    }
    validated = validate_workflow(definition)
    assert validated["edges"] == [
        {"source": "answer", "target": "out"},
        {"source": "in", "target": "answer"},
    ]
    result = execute_workflow(
        definition,
        input_text="问题",
        pipeline=_Pipeline(),
        user_id="u1",
        allowed_groups=["*"],
    )
    assert result["output"] == "回答 [1]"
    assert result["citations"][0]["source"] == "policy.md"

    cyclic = {
        "nodes": [
            {"id": "a", "type": "input", "config": {}},
            {"id": "b", "type": "output", "config": {}},
        ],
        "edges": [
            {"source": "a", "target": "b"},
            {"source": "b", "target": "a"},
        ],
    }
    with pytest.raises(WorkflowValidationError):
        validate_workflow(cyclic)

    invalid_nodes = {"nodes": ["not-a-node"], "edges": []}
    with pytest.raises(WorkflowValidationError):
        validate_workflow(invalid_nodes)

    invalid_top_k = {
        "nodes": [
            {"id": "in", "type": "input", "config": {}},
            {"id": "answer", "type": "answer", "config": {"top_k": "many"}},
        ],
        "edges": [{"source": "in", "target": "answer"}],
    }
    with pytest.raises(WorkflowValidationError):
        execute_workflow(
            invalid_top_k,
            input_text="问题",
            pipeline=_Pipeline(),
            user_id="u1",
            allowed_groups=["*"],
        )


def test_provider_and_connector_runtime_registration():
    sentinel = object()
    register_llm_provider("test-provider", lambda cfg: sentinel)
    assert create_llm({"backend": "test-provider"}) is sentinel
    factory = lambda config: {"config": config}
    register_connector("test-connector", factory)
    from src.connectors.service import build_connector

    assert build_connector("test-connector", {"value": 1}) == {"config": {"value": 1}}


def test_public_share_origin_policy_and_token_hash():
    assert shares._token_hash("abc") == shares._token_hash("abc")
    assert shares._normalize_origins(["https://Example.com/"]) == ["https://example.com"]
    with pytest.raises(HTTPException) as caught:
        shares._normalize_origins(["*"])
    assert caught.value.status_code == 422
    for invalid in (
        "https://example.com/path",
        "https://example.com?query=1",
        "https://user:pass@example.com",
    ):
        with pytest.raises(HTTPException):
            shares._normalize_origins([invalid])


def test_public_share_cors_middleware_allows_only_share_origin():
    app = FastAPI()
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:8000"],
        allow_credentials=True,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type"],
    )
    app.add_middleware(
        PublicShareCORSMiddleware,
        allow_origin=lambda token, origin: (
            token == "public-token" and origin == "https://partner.example"
        ),
    )

    @app.get("/api/v1/public/shares/public-token")
    def marker():
        return {"ok": True}

    @app.post("/api/v1/public/shares/public-token/ask")
    def ask():
        return {"answer": "ok"}

    with TestClient(app) as client:
        preflight = client.options(
            "/api/v1/public/shares/public-token/ask",
            headers={
                "Origin": "https://partner.example",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        assert preflight.status_code == 204
        assert preflight.headers["access-control-allow-origin"] == "https://partner.example"
        response = client.get(
            "/api/v1/public/shares/public-token",
            headers={"Origin": "https://partner.example"},
        )
        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == "https://partner.example"
        denied = client.options(
            "/api/v1/public/shares/public-token/ask",
            headers={
                "Origin": "https://attacker.example",
                "Access-Control-Request-Method": "POST",
            },
        )
        assert denied.status_code == 403
        assert "access-control-allow-origin" not in denied.headers


def test_exact_50_mib_upload_stream_and_over_limit_cleanup(tmp_path):
    source = tmp_path / "upload.bin"
    block = b"x" * (1024 * 1024)
    with source.open("wb") as handle:
        for _ in range(50):
            handle.write(block)
    destination = tmp_path / "stored.bin"
    with source.open("rb") as handle:
        upload = UploadFile(file=handle, filename="upload.bin")
        size = chat_routes._save_upload_stream(
            upload, destination, 50 * 1024 * 1024
        )
    assert size == 50 * 1024 * 1024
    assert destination.stat().st_size == size

    with source.open("ab") as handle:
        handle.write(b"z")
    rejected = tmp_path / "rejected.bin"
    with source.open("rb") as handle:
        upload = UploadFile(file=handle, filename="upload.bin")
        with pytest.raises(HTTPException) as caught:
            chat_routes._save_upload_stream(
                upload, rejected, 50 * 1024 * 1024
            )
    assert caught.value.status_code == 413
    assert not rejected.exists()
    assert not list(tmp_path.glob(".rejected.bin.*.part"))


def test_large_line_oriented_table_text_splits_in_linear_time():
    text = "\n".join(f"台账行 {index} 编号 {index:06d}" for index in range(10000))
    started = time.perf_counter()
    chunks = ChineseTextSplitter(chunk_size=900, chunk_overlap=100).split_text(text)
    elapsed = time.perf_counter() - started
    assert chunks
    assert elapsed < 2.0
