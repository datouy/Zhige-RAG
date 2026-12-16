from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.document_loader import load_document
from src.document_files import DocumentFileError, find_original_document
from src.embeddings_provider import create_embedding
from src.llm_provider import OpenAICompatLLM, create_llm
from src.pdf_layout import (
    attach_layout_metadata,
    bbox_for_chunk,
    render_pdf_page_png,
    table_to_markdown,
)
from src.query_expansion import rule_based_query_variants
from src.rag_pipeline import RAGPipeline
from src.text_splitter import ChineseTextSplitter, Chunk
from src.vector_store import Hit


def test_chinese_splitter_preserves_sentences_and_overlap():
    splitter = ChineseTextSplitter(
        chunk_size=24,
        chunk_overlap=8,
        min_chunk_size=1,
        separators=["。", "\n"],
    )
    chunks = splitter.split_text(
        "第一条规定住宿标准为每晚四百五十元。第二条规定报销应在七日内提交。",
        metadata={"source": "制度.md"},
    )

    assert len(chunks) == 2
    assert all(chunk.text.endswith("。") for chunk in chunks)
    assert chunks[1].text.startswith("每晚四百五十元。")
    assert "第二条规定报销" in chunks[1].text
    assert chunks[1].metadata["source"] == "制度.md"


def test_openai_blank_content_does_not_leak_reasoning_tokens():
    parsed = OpenAICompatLLM._parse_content(
        {
            "choices": [
                {"message": {"content": "", "reasoning_content": "可验证结论"}}
            ],
            "usage": {"completion_tokens_details": {"reasoning_tokens": 128}},
        }
    )

    assert parsed == ""


def test_openai_blank_content_keeps_non_reasoning_compat_fallback():
    parsed = OpenAICompatLLM._parse_content(
        {
            "choices": [
                {"message": {"content": "", "reasoning_content": "服务正文"}}
            ],
            "usage": {"completion_tokens_details": {"reasoning_tokens": 0}},
        }
    )

    assert parsed == "服务正文"


def test_markdown_loader_keeps_table_structure(tmp_path):
    path = tmp_path / "规格.md"
    path.write_text(
        "# 产品规格\n\n| 项目 | 参数 |\n|---|---|\n| 屏幕 | 6.8 英寸 |\n| 电池 | 5500mAh |\n",
        encoding="utf-8",
    )

    docs = load_document(path)

    assert len(docs) == 1
    assert "| 屏幕 | 6.8 英寸 |" in docs[0].content
    assert "| 电池 | 5500mAh |" in docs[0].content


def test_pdf_loader_emits_page_coordinates(tmp_path):
    import pymupdf

    path = tmp_path / "制度.pdf"
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), "Audit approval requires finance review.")
    for x in (72, 180, 300):
        page.draw_line((x, 100), (x, 150))
    for y in (100, 125, 150):
        page.draw_line((72, y), (300, y))
    page.insert_text((82, 116), "Item")
    page.insert_text((190, 116), "Limit")
    page.insert_text((82, 141), "Hotel")
    page.insert_text((190, 141), "450 CNY")
    document.save(path)
    document.close()

    docs = load_document(path)

    assert len(docs) == 1
    assert docs[0].metadata["layout_engine"] == "pdfplumber"
    assert docs[0].metadata["has_tables"] is True
    assert docs[0].metadata["_pdf_word_boxes"]
    assert len(docs[0].metadata["_pdf_page_bbox"]) == 4
    assert "| Hotel | 450 CNY |" in docs[0].content
    image = render_pdf_page_png(path, 1, docs[0].metadata["_pdf_page_bbox"])
    assert image.startswith(b"\x89PNG")


def test_pdf_layout_table_and_chunk_bbox():
    markdown = table_to_markdown(
        [["Item", "Limit"], ["Hotel", "450 CNY"], [None, "350 CNY"]]
    )
    chunk = Chunk(
        text="Hotel 450 CNY",
        index=0,
        metadata={
            "_pdf_word_boxes": [
                [10, 20, 40, 30, "Hotel"],
                [45, 20, 90, 30, "450"],
                [95, 20, 130, 30, "CNY"],
            ],
            "_pdf_page_bbox": [0, 0, 200, 300],
        },
    )
    attach_layout_metadata(chunk)

    assert "| Hotel | 450 CNY |" in markdown
    assert bbox_for_chunk(chunk.text, [], [0, 0, 200, 300]) == [0.0, 0.0, 200.0, 300.0]
    assert chunk.metadata["page_bbox"] == "[10.0,20.0,130.0,30.0]"
    assert "_pdf_word_boxes" not in chunk.metadata


def test_original_file_lookup_is_tenant_scoped(tmp_path):
    user_id = "00000000-0000-0000-0000-000000000001"
    user_dir = tmp_path / user_id[:8]
    user_dir.mkdir()
    expected = user_dir / "员工手册.pdf"
    expected.write_bytes(b"%PDF-1.4")

    assert find_original_document(tmp_path, user_id, "员工手册.pdf") == expected.resolve()
    assert find_original_document(tmp_path, "ffffffff-0000-0000-0000-000000000002", "员工手册.pdf") is None
    with pytest.raises(DocumentFileError):
        find_original_document(tmp_path, user_id, "../员工手册.pdf")


def test_rrf_uses_rank_and_not_raw_score_magnitude():
    lists = [
        [
            Hit("lexical-only", "keyword hit", 0.99, {"_score_kind": "keyword"}),
            Hit("shared", "shared", 0.30, {}),
        ],
        [
            Hit("shared", "shared", 0.30, {}),
            Hit("semantic-only", "semantic hit", 0.80, {}),
        ],
    ]

    fused = object.__new__(RAGPipeline)._rrf_fuse_variants(lists, limit=3)

    assert [hit.id for hit in fused] == ["shared", "lexical-only", "semantic-only"]
    assert fused[0].metadata["_fusion_rank"] == 0
    assert fused[0].score == 0.30


def test_rule_based_query_expansion_decomposes_distributed_questions():
    variants = rule_based_query_variants(
        "一线城市住宿标准和报销时限分别是什么？", max_variants=5
    )

    assert variants[0].startswith("一线城市住宿标准")
    assert "一线城市住宿标准是什么" in variants
    assert "报销时限是什么" in variants


def test_rule_based_query_expansion_handles_comparisons():
    variants = rule_based_query_variants(
        "viewer 和 editor 有什么区别？", max_variants=5
    )

    assert any("viewer的定义" in variant for variant in variants)
    assert any("editor的定义" in variant for variant in variants)


def test_complex_query_sufficiency_rejects_unrelated_candidates():
    pipeline = object.__new__(RAGPipeline)
    pipeline.config = {
        "retrieval": {"complex_query_expansion": True},
        "decision": {"retrieval_sufficiency": {"enabled": False}},
    }
    hits = [Hit("1", "员工可以在休息室领取咖啡。", 0.2, {})]

    assert pipeline._assess_retrieval_sufficiency(
        "住宿标准和报销时限分别是什么？", hits
    ) is False


def test_answer_cache_key_hashes_full_question_instead_of_truncating_prefix():
    vector_store = SimpleNamespace(
        collection_name="kb-product",
        lexical_signature="lexical-v1",
        count=lambda: 10,
        _mutation_version=0,
    )
    pipeline = object.__new__(RAGPipeline)
    pipeline.vector_store = vector_store
    shared_prefix = "岗位说明：" + "产品职责与安全边界。" * 35
    first = shared_prefix + "请评估推荐模型 V2 进入 5% 灰度。"
    second = shared_prefix + "请设计面向新用户的首购优惠活动。"

    assert pipeline._answer_cache_key(first, 8, None, ["*"]) != (
        pipeline._answer_cache_key(second, 8, None, ["*"])
    )


def test_remote_llm_and_embedding_backends_construct_without_optional_runtime():
    llm = create_llm(
        {
            "backend": "openai",
            "openai": {
                "base_url": "https://example.invalid/v1",
                "model": "test-chat",
                "api_key": "test-key",
            },
        }
    )
    embedding = create_embedding(
        {
            "backend": "openai",
            "openai": {
                "base_url": "https://example.invalid/v1",
                "model": "test-embedding",
                "api_key": "test-key",
            },
        }
    )

    assert llm.model_name == "test-chat"
    assert embedding.model_name == "test-embedding"
    with pytest.raises(ValueError, match="未知的 llm.backend"):
        create_llm({"backend": "missing"})
    with pytest.raises(ValueError, match="未知的 embedding.backend"):
        create_embedding({"backend": "missing"})
