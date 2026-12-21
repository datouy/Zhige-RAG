from __future__ import annotations

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.routes import chat as chat_routes
from src.rag_pipeline import RAGPipeline
from src.vector_store import ChromaStore, Hit


class _FakeBM25:
    def __init__(self, results):
        self.results = results
        self.records = {
            chunk_id: (
                f"text for {chunk_id}",
                {"source": f"{chunk_id}.md", "chunk_index": 0},
            )
            for chunk_id, _score in results
        }

    def search(self, _query, top_k=5, where=None):
        return list(self.results)[:top_k]

    def get_by_id(self, chunk_id):
        return self.records.get(chunk_id)


class _FakeStore:
    collection_name = "diagnostic-kb"
    lexical_signature = "lexical-v1"
    hybrid_enabled = True

    def __init__(self, hits):
        self.hits = hits
        self.calls = []

    def query(
        self,
        query_text,
        top_k=5,
        where=None,
        score_threshold=0.0,
        keyword_query=None,
    ):
        self.calls.append(
            {
                "query_text": query_text,
                "top_k": top_k,
                "where": where,
                "keyword_query": keyword_query,
            }
        )
        return list(self.hits[:top_k])


def _pipeline(hits, *, reranker=None, retrieval_overrides=None, rerank_cfg=None):
    pipeline = object.__new__(RAGPipeline)
    retrieval_cfg = {
        "top_k": 2,
        "min_score": 0.15,
        "keyword_min_score": 0.60,
        "multiquery_enabled": False,
        "complex_query_expansion": False,
        "neighbor_expand": False,
        "hyde_enabled": False,
        "status_filter": True,
        "acl_filter": True,
        "rerank_candidates": 6,
    }
    retrieval_cfg.update(retrieval_overrides or {})
    pipeline.config = {
        "retrieval": retrieval_cfg,
        "embedding": {"query_instruction": ""},
        "reranker": rerank_cfg or {"min_relevance": 0.3},
        "decision": {},
    }
    pipeline.vector_store = _FakeStore(hits)
    pipeline.reranker = reranker
    pipeline.llm = None
    pipeline.prompts = None
    pipeline.decision_provider = None
    return pipeline


def test_hybrid_fusion_records_channel_ranks_without_reordering():
    store = object.__new__(ChromaStore)
    store.hybrid_fetch_k = 5
    store.hybrid_bm25_weight = 0.5
    store._ensure_bm25 = lambda: _FakeBM25(
        [("keyword-only", 3.0), ("both", 1.0)]
    )
    vector_hits = [
        Hit("both", "both channels", 0.82, {"source": "both.md"}),
        Hit("vector-only", "dense only", 0.61, {"source": "vector.md"}),
    ]

    fused = store._fuse_hybrid("q", vector_hits, top_k=5, where=None)

    assert [hit.id for hit in fused] == ["both", "vector-only", "keyword-only"]
    both = next(hit for hit in fused if hit.id == "both")
    assert both.metadata["_matched_channels"] == ["vector", "keyword"]
    assert both.metadata["_vector_rank"] == 0
    assert both.metadata["_keyword_rank"] == 1
    assert both.metadata["_keyword_raw_score"] == 1.0
    assert both.metadata["_keyword_score"] == 0.5

    keyword_only = next(hit for hit in fused if hit.id == "keyword-only")
    assert keyword_only.metadata["_score_kind"] == "keyword"
    assert keyword_only.metadata["_matched_channels"] == ["keyword"]
    assert keyword_only.metadata["_vector_rank"] is None
    assert keyword_only.score == 0.75


def test_inspect_retrieval_explains_ready_evidence_and_minimises_metadata():
    hits = [
        Hit(
            "v1",
            "一线城市住宿标准为每晚 600 元，报销须在七日内提交。",
            0.82,
            {
                "title": "差旅制度",
                "source": "travel.md",
                "page": 2,
                "heading_path": "['差旅制度']",
                "_score_kind": "vector",
                "_matched_channels": ["vector", "keyword"],
                "_vector_rank": 0,
                "_vector_score": 0.82,
                "_keyword_rank": 2,
                "_keyword_score": 0.71,
                "_fusion_rank": 0,
                "acl": "finance",
                "_pdf_word_boxes": [[1, 2, 3, 4]],
            },
        ),
        Hit(
            "k1",
            "报销时限为七日内，需附发票。",
            0.7,
            {
                "title": "报销细则",
                "source": "expense.md",
                "_score_kind": "keyword",
                "_matched_channels": ["keyword"],
                "_fusion_rank": 1,
            },
        ),
    ]
    pipeline = _pipeline(hits)

    result = pipeline.inspect_retrieval("住宿标准和报销时限是什么？", top_k=2)

    assert result["decision"]["answerable"] is True
    assert result["decision"]["code"] == "evidence_ready"
    assert result["summary"]["final_count"] == 2
    assert result["summary"]["variant_count"] == 1
    assert result["trace"]["variants"] == [result["normalized_query"]]
    assert result["trace"]["variant_results"][0]["hit_count"] == 2
    assert result["trace"]["threshold"]["passed"] is True
    assert result["trace"]["threshold"]["mode"] == "semantic"
    assert result["timings"]["total_ms"] >= 0

    first = result["reranked"][0]
    assert first["title"] == "差旅制度"
    assert first["section"] == "差旅制度"
    assert first["matched_channels"] == ["vector", "keyword"]
    assert first["vector_rank"] == 0 and first["keyword_rank"] == 2
    assert first["fusion_rank"] == 0
    assert "acl" not in first and "_pdf_word_boxes" not in str(result)


def test_inspect_retrieval_reports_threshold_and_rerank_blocks():
    low = [Hit("weak", "只是弱相关", 0.05, {"source": "weak.md"})]
    blocked = _pipeline(low).inspect_retrieval("无关问题")
    assert blocked["decision"]["answerable"] is False
    assert blocked["decision"]["code"] == "threshold_blocked"
    assert blocked["summary"]["final_count"] == 0
    assert blocked["trace"]["threshold"]["passed"] is False

    class _LowReranker:
        def rerank(self, _query, hits, top_n=3):
            return [
                Hit(hit.id, hit.text, 0.01, {**hit.metadata, "_rerank_score": 0.01})
                for hit in hits[:top_n]
            ]

    reranked = _pipeline(
        [Hit("candidate", "初检相关但重排低分", 0.8, {"source": "doc.md"})],
        reranker=_LowReranker(),
    ).inspect_retrieval("问题")
    assert reranked["summary"]["pre_rerank_count"] == 1
    assert reranked["summary"]["final_count"] == 0
    assert reranked["decision"]["code"] == "rerank_filtered"
    assert reranked["summary"]["rerank_applied"] is True


def test_inspect_retrieval_skips_hyde_by_default_and_can_opt_in():
    class _SpyLLM:
        gen_cfg = {}

        def __init__(self):
            self.calls = 0

        def chat(self, _messages, _cfg, stream=False):
            self.calls += 1
            return "假设住宿标准为每晚六百元。"

    hits = [Hit("v1", "住宿标准为每晚六百元。", 0.8, {"source": "travel.md"})]
    pipeline = _pipeline(
        hits,
        retrieval_overrides={
            "multiquery_enabled": True,
            "max_query_variants": 3,
            "hyde_enabled": True,
        },
    )
    spy = _SpyLLM()
    pipeline.llm = spy

    without_hyde = pipeline.inspect_retrieval("请问一下住宿标准是多少")
    assert spy.calls == 0
    assert without_hyde["summary"]["hyde_configured"] is True
    assert without_hyde["summary"]["hyde_applied"] is False
    assert without_hyde["trace"]["hyde_allowed"] is False

    with_hyde = pipeline.inspect_retrieval("请问一下住宿标准是多少", include_hyde=True)
    assert spy.calls == 1
    assert with_hyde["summary"]["hyde_applied"] is True
    assert any("假设住宿标准" in variant for variant in with_hyde["trace"]["variants"])


def test_inspect_retrieval_previews_extractive_answer_gate():
    class _FakeEmbedding:
        def encode(self, texts, batch_size=1, show_progress=False):
            vectors = []
            for index, _text in enumerate(texts):
                vectors.append([1.0, 0.0] if index == 0 else [0.0, 1.0])
            return vectors

    unrelated = _pipeline(
        [Hit("v1", "员工可以在休息室领取咖啡。", 0.7, {"source": "office.md"})]
    )
    unrelated.config["llm"] = {"backend": "extractive"}
    unrelated.config["rag"] = {
        "extractive": {
            "min_query_coverage": 0.22,
            "min_term_hits": 1,
            "semantic_rescue_threshold": 0.66,
            "semantic_candidates": 4,
        }
    }
    unrelated.embedding = _FakeEmbedding()

    blocked = unrelated.inspect_retrieval("火星基地门票多少钱？")

    assert blocked["summary"]["final_count"] == 1
    assert blocked["answer_gate"]["mode"] == "extractive"
    assert blocked["answer_gate"]["would_answer"] is False
    assert blocked["answer_gate"]["reason"] == "insufficient_evidence"
    assert blocked["decision"]["answerable"] is False
    assert blocked["decision"]["code"] == "extractive_gate_blocked"

    relevant = _pipeline(
        [Hit("v1", "一线城市住宿标准为每晚六百元。", 0.8, {"source": "travel.md"})]
    )
    relevant.config["llm"] = {"backend": "extractive"}
    relevant.config["rag"] = {
        "extractive": {"min_query_coverage": 0.22, "min_term_hits": 1}
    }
    relevant.embedding = _FakeEmbedding()

    passed = relevant.inspect_retrieval("一线城市住宿标准是多少？")

    assert passed["answer_gate"]["would_answer"] is True
    assert passed["answer_gate"]["reason"] == "lexical_coverage"
    assert passed["decision"]["answerable"] is True
    assert passed["decision"]["code"] == "evidence_ready"

    structured = _pipeline(
        [
            Hit(
                "refs",
                "[1] 第一条文献。\n[2] 第二条文献。",
                0.8,
                {
                    "source": "paper.md",
                    "entry_count": "2",
                    "chunk_prefix": "参考文献｜2条",
                },
            )
        ]
    )
    structured.config["llm"] = {"backend": "extractive"}
    structured.embedding = _FakeEmbedding()
    counted = structured.inspect_retrieval("参考文献有多少条？")
    assert counted["answer_gate"]["mode"] == "structured"
    assert counted["answer_gate"]["entry_count"] == 2
    assert counted["decision"]["answerable"] is True


def test_retrieval_inspect_endpoint_is_authenticated_and_sanitises_payload(monkeypatch):
    payload = {
        "query": "住宿标准",
        "normalized_query": "住宿标准",
        "summary": {
            "requested_k": 4,
            "initial_k": 4,
            "variant_count": 1,
            "pre_rerank_count": 1,
            "rerank_applied": False,
            "rerank_dropped": 0,
            "final_count": 1,
            "distinct_sources": 1,
            "hybrid_enabled": True,
            "sufficiency": None,
        },
        "decision": {"answerable": True, "code": "evidence_ready", "message": "ok"},
        "timings": {"retrieval_ms": 2.0, "rerank_ms": 0.0, "total_ms": 2.0},
        "trace": {"variants": ["住宿标准"], "variant_results": []},
        "reranked": [
            {
                "id": "v1",
                "rank": 1,
                "title": "差旅制度",
                "source": "travel.md",
                "page": 2,
                "text": "一线城市住宿标准为每晚 600 元。",
                "matched_channels": ["vector", "keyword"],
            }
        ],
    }

    class _Pipeline:
        def inspect_retrieval(
            self, query, top_k=None, allowed_groups=None, include_hyde=False
        ):
            assert query == "住宿标准"
            assert allowed_groups == ["*", "finance"]
            assert include_hyde is False
            return dict(payload)

    monkeypatch.setattr(
        chat_routes,
        "_resolve_kb",
        lambda *_args, **_kwargs: {
            "id": "kb-1",
            "name": "差旅库",
            "collection_name": "kb-1-collection",
            "owner_id": "user-1",
            "access_role": "owner",
        },
    )
    monkeypatch.setattr(
        chat_routes, "get_runtime_pipeline", lambda *_args, **_kwargs: _Pipeline()
    )
    monkeypatch.setattr(
        chat_routes,
        "get_runtime_config",
        lambda: {
            "retrieval": {
                "acl_filter": True,
                "multiquery_enabled": True,
                "complex_query_expansion": True,
                "neighbor_expand": True,
                "min_score": 0.15,
                "keyword_min_score": 0.6,
            },
            "vector_store": {"hybrid": {"enabled": True}},
            "reranker": {"enabled": False},
        },
    )

    app = FastAPI()
    app.include_router(chat_routes.router)
    app.dependency_overrides[chat_routes.get_current_user] = lambda: SimpleNamespace(
        id="user-1", department="finance"
    )
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/retrieval/inspect",
            json={"query": "  住宿标准  ", "kb_id": "kb-1", "top_k": 4},
        )

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["kb"]["name"] == "差旅库"
    assert data["reranked"][0]["title"] == "差旅制度"
    assert data["conflicts"] == []
    assert data["strategy"]["hybrid_enabled"] is True


def test_retrieval_inspect_endpoint_rejects_blank_query(monkeypatch):
    monkeypatch.setattr(
        chat_routes, "get_runtime_config", lambda: {"retrieval": {}}
    )
    app = FastAPI()
    app.include_router(chat_routes.router)
    app.dependency_overrides[chat_routes.get_current_user] = lambda: SimpleNamespace(
        id="user-1", department=""
    )
    with TestClient(app) as client:
        response = client.post("/api/v1/retrieval/inspect", json={"query": "   "})

    assert response.status_code == 400
    assert "不能为空" in response.json()["detail"]
