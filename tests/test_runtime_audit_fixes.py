from __future__ import annotations

import threading
import importlib.util
from types import SimpleNamespace
from collections import OrderedDict
from pathlib import Path

import pytest
import yaml
from starlette.requests import Request

from api.routes import chat as chat_routes
from api.routes import shares
from api import deps as api_deps
from src.rag_pipeline import RAGPipeline, _safe_stream_error
from src.retrieval_utils import RetrievalUnavailableError


ROOT = Path(__file__).resolve().parents[1]


class _VectorStore:
    collection_name = "kb-one"
    lexical_signature = "sig"

    def count(self):
        return 1

    def content_revision(self):
        return "r1"

    def query(
        self,
        *,
        query_text,
        top_k,
        where,
        score_threshold,
        keyword_query=None,
    ):
        del query_text, top_k, where, score_threshold, keyword_query
        raise RuntimeError("vector backend disconnected")


def test_answer_cache_is_user_scoped_and_invalidates_only_current_kb():
    pipeline = object.__new__(RAGPipeline)
    pipeline.config = {"retrieval": {}}
    pipeline.vector_store = _VectorStore()
    pipeline._answer_cache = {}
    pipeline._answer_cache_lock = threading.Lock()
    pipeline._retrieval_cache = OrderedDict()
    pipeline._retrieval_cache_lock = threading.Lock()

    alice = pipeline._answer_cache_key(
        "我的报销标准是什么", 8, None, ["*"], user_id="alice"
    )
    bob = pipeline._answer_cache_key(
        "我的报销标准是什么", 8, None, ["*"], user_id="bob"
    )
    assert alice != bob

    pipeline._answer_cache[alice] = (0.0, object())
    pipeline._answer_cache[("kb-two", "question")] = (0.0, object())
    pipeline._retrieval_cache[alice] = (0.0, [])
    pipeline._retrieval_cache[("kb-two", "question")] = (0.0, [])
    pipeline.invalidate_answer_cache("kb-one")

    assert alice not in pipeline._answer_cache
    assert alice not in pipeline._retrieval_cache
    assert ("kb-two", "question") in pipeline._answer_cache
    assert ("kb-two", "question") in pipeline._retrieval_cache


def test_retrieval_backend_failure_maps_to_retryable_503():
    pipeline = object.__new__(RAGPipeline)
    pipeline.config = {"retrieval": {"score_threshold": 0.0}}
    pipeline.vector_store = _VectorStore()
    pipeline._retrieval_cache = OrderedDict()
    pipeline._retrieval_cache_lock = threading.Lock()

    with pytest.raises(RetrievalUnavailableError):
        pipeline._cached_vector_query("question", 5, None)

    error = RetrievalUnavailableError("safe")
    stream_error = _safe_stream_error(error)
    assert stream_error["code"] == "retrieval_backend_unavailable"
    response = chat_routes._generation_failure_http(error)
    assert response is not None
    assert response.status_code == 503
    assert response.headers["X-Zhige-Error-Code"] == "retrieval_backend_unavailable"


def test_public_share_does_not_inherit_owner_memory_or_local_path(monkeypatch):
    row = SimpleNamespace(user_id="owner", kb_id="kb", token_prefix="prefix")
    owner = SimpleNamespace(id="owner")
    kb = SimpleNamespace(
        id="kb",
        name="Public KB",
        collection_name="kb-public",
        user_id="owner",
    )
    captured = {}

    class _Pipeline:
        def answer(self, question, **kwargs):
            captured["question"] = question
            captured.update(kwargs)
            return SimpleNamespace(
                answer="answer",
                sources=[
                    {
                        "source": r"C:\private\finance\policy.pdf",
                        "title": "Policy",
                        "cite": (
                            "[1] Policy (C:\\private\\finance\\policy.pdf, 2 页); "
                            "[2] Backup (\\\\server\\share\\backup.pdf, 3 页)"
                        ),
                    }
                ],
                verification={},
            )

    monkeypatch.setattr(shares, "_active_share", lambda db, token: row)
    monkeypatch.setattr(shares, "_check_origin", lambda row, request: None)
    monkeypatch.setattr(shares, "get_accessible_kb", lambda db, user, kb_id, role: (kb, role))
    monkeypatch.setattr(shares, "get_runtime_pipeline", lambda **kwargs: _Pipeline())

    class _DB:
        def get(self, model, user_id):
            assert user_id == "owner"
            return owner

    result = shares.public_share_ask(
        "token",
        shares.PublicAskBody(question="公开问题"),
        Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/api/v1/public/shares/token/ask",
                "headers": [],
                "client": ("127.0.0.1", 12345),
                "server": ("testserver", 80),
                "scheme": "http",
                "query_string": b"",
                "root_path": "",
            }
        ),
        db=_DB(),
    )

    assert captured["user_id"] is None
    assert captured["allowed_groups"] == ["*"]
    assert result["sources"][0]["source"] == "policy.pdf"
    assert result["sources"][0]["cite"] == (
        "[1] Policy (policy.pdf, 2 页); [2] Backup (backup.pdf, 3 页)"
    )
    assert shares._public_source_label("https://docs.example/policy.pdf") == (
        "https://docs.example/policy.pdf"
    )
    assert shares._public_source_label("file:///C:/private/policy.pdf") == "policy.pdf"
    assert shares._public_source_label("raw://private/key/policy.pdf") == "policy.pdf"


def test_federated_search_concurrency_is_bounded(monkeypatch):
    for raw, expected in (("3", 3), ("0", 1), ("999", 32), ("bad", 8)):
        monkeypatch.setenv("FEDERATED_SEARCH_CONCURRENCY", raw)
        assert chat_routes._federated_concurrency_limit() == expected

    with pytest.raises(RetrievalUnavailableError):
        chat_routes._raise_if_federated_backend_is_unavailable(
            [{"id": "kb-one"}], []
        )
    chat_routes._raise_if_federated_backend_is_unavailable(
        [{"id": "kb-one"}], [[]]
    )

    config = yaml.safe_load(
        (ROOT / "k8s" / "configmap.yaml").read_text(encoding="utf-8")
    )
    assert config["data"]["FEDERATED_SEARCH_CONCURRENCY"] == "8"


def test_connector_invalidation_targets_requested_collection(monkeypatch):
    calls = []
    monkeypatch.setattr(
        api_deps,
        "_pipeline",
        SimpleNamespace(
            _shared_cache=None,
            invalidate_answer_cache=lambda collection: calls.append(collection),
        ),
    )
    api_deps.invalidate_runtime_cache_without_loading(
        {"collection_name": "kb-two"}
    )
    assert calls == ["kb-two"]


def test_k8s_worker_metrics_and_gunicorn_cleanup_are_isolated():
    for filename in ("deployment.yaml", "ha.yaml"):
        docs = list(
            yaml.safe_load_all(
                (ROOT / "k8s" / filename).read_text(encoding="utf-8")
            )
        )
        deployment = next(doc for doc in docs if doc and doc.get("kind") == "Deployment")
        worker = next(
            item
            for item in deployment["spec"]["template"]["spec"]["containers"]
            if item.get("name") == "ingest-worker"
        )
        metrics_env = next(
            item for item in worker["env"] if item.get("name") == "PROMETHEUS_MULTIPROC_DIR"
        )
        assert metrics_env["value"] == ""

    hook = (ROOT / "gunicorn.conf.py").read_text(encoding="utf-8")
    assert "def child_exit" in hook
    assert "mark_process_dead" in hook
    for filename in ("Dockerfile", "Dockerfile.lite"):
        assert "--config gunicorn.conf.py" in (
            ROOT / filename
        ).read_text(encoding="utf-8")


def test_gunicorn_child_exit_marks_worker_dead(monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "zhige_gunicorn_conf", ROOT / "gunicorn.conf.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    calls = []

    from prometheus_client import multiprocess

    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", "/tmp/metrics")
    monkeypatch.setattr(
        multiprocess,
        "mark_process_dead",
        lambda pid, path: calls.append((pid, path)),
    )
    module.child_exit(None, SimpleNamespace(pid=4321))
    assert calls == [(4321, "/tmp/metrics")]
