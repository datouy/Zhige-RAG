from __future__ import annotations

import json
from datetime import timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.conflict_detection import detect_conflicts
from src.data_quality import run_data_pipeline
from src.db.models import (
    Base,
    DocumentRecord,
    DocumentTable,
    GovernanceReminder,
    KnowledgeBase,
    User,
)
from src.document_loader import load_document
from src.federated_search import fuse_federated_hits
from src.governance_service import sync_reminders
from src.table_query import (
    TableQueryError,
    execute_sql,
    natural_language_to_sql,
    query_table,
)
from src.text_splitter import Chunk, RecursiveTextSplitter
from src.vector_store import Hit
from src.version_service import (
    compute_chunk_diff,
    create_version_snapshot,
    version_diff,
)
from src.utils import utcnow


@pytest.fixture()
def db_session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()


def test_cross_kb_rrf_fuses_ranks_and_deduplicates_text():
    list_a = [
        Hit("a1", "相同制度文本", 0.9, {"kb_id": "kb-a"}),
        Hit("a2", "甲库独有", 0.8, {"kb_id": "kb-a"}),
    ]
    list_b = [
        Hit("b1", "乙库独有", 0.95, {"kb_id": "kb-b"}),
        Hit("b2", "相同制度文本", 0.7, {"kb_id": "kb-b"}),
    ]
    fused = fuse_federated_hits([list_a, list_b], limit=3)
    assert len(fused) == 3
    assert fused[0].text == "相同制度文本"
    assert fused[0].metadata["_federated_match_count"] == 2
    assert set(fused[0].metadata["_duplicate_kb_ids"]) == {"kb-a", "kb-b"}
    assert len({hit.text for hit in fused}) == 3


def test_version_snapshot_and_chunk_diff(db_session):
    user = User(id="u1", username="owner", email="owner@example.com")
    kb = KnowledgeBase(
        id="k1",
        user_id="u1",
        name="制度库",
        collection_name="c1",
        is_default=True,
    )
    record = DocumentRecord(
        id="d1", user_id="u1", kb_id="k1", source="policy.md", title="制度"
    )
    db_session.add_all([user, kb, record])
    db_session.commit()

    first = [Chunk("第一条 差旅标准为 800 元", 0, {"source": "policy.md", "page": 1})]
    version1, created = create_version_snapshot(
        db_session,
        record=record,
        chunks=first,
        actor_id="u1",
        change_note="初版",
        sidecar={"tables": [{"table_id": "tbl_1", "rows": [["上海", "800"]]}]},
    )
    db_session.commit()
    assert created is True
    assert version1.version_no == 1
    assert record.current_version_id == version1.id
    assert json.loads(version1.sidecar_json)["tables"][0]["table_id"] == "tbl_1"

    second = [Chunk("第一条 差旅标准为 1200 元", 0, {"source": "policy.md", "page": 1})]
    version2, created = create_version_snapshot(
        db_session, record=record, chunks=second, actor_id="u1", change_note="调整标准"
    )
    db_session.commit()
    assert created is True
    assert version2.version_no == 2
    diff = version_diff(db_session, record, version1.id, version2.id)
    assert diff["summary"]["modified"] == 1
    assert "800" in diff["changes"][0]["from_text"]
    assert "1200" in diff["changes"][0]["to_text"]

    raw_diff = compute_chunk_diff(
        [{"index": 0, "text": "A"}], [{"index": 0, "text": "B"}]
    )
    assert raw_diff["summary"]["modified"] == 1


def test_governance_reminders_cover_expiry_review_and_index_failure(db_session):
    now = utcnow()
    record = DocumentRecord(
        id="d1",
        user_id="u1",
        kb_id="k1",
        source="manual.pdf",
        title="产品手册",
        responsible_user_id="u1",
        review_interval_days=30,
        created_at=now - timedelta(days=60),
        last_indexed_at=now - timedelta(days=60),
        valid_until=now + timedelta(days=5),
        index_status="failed",
    )
    db_session.add(record)
    db_session.commit()
    rows = sync_reminders(db_session, [record], now=now, warning_days=30)
    db_session.commit()
    kinds = {row.kind for row in rows}
    assert kinds == {"expiring", "overdue_review", "index_failed"}
    assert all(row.assigned_to == "u1" for row in rows)
    assert db_session.query(GovernanceReminder).count() == 3
    record.last_reviewed_at = now
    record.valid_until = now + timedelta(days=120)
    record.index_status = "indexed"
    sync_reminders(db_session, [record], now=now, warning_days=30)
    db_session.commit()
    assert {
        row.status for row in db_session.query(GovernanceReminder).all()
    } == {"resolved"}


def test_csv_preserves_structured_rows_and_table_chunks(tmp_path):
    path = tmp_path / "budget.csv"
    path.write_text("城市,类别,金额\n上海,住宿,800\n北京,住宿,900\n", encoding="utf-8")
    docs = load_document(path)
    assert len(docs) == 1
    assert json.loads(docs[0].metadata["_table_rows_json"])[1] == ["上海", "住宿", "800"]
    chunks, report = run_data_pipeline(
        docs,
        {"data_quality": {"deep_clean": False, "breadcrumb_in_chunk": False}},
        RecursiveTextSplitter(chunk_size=200),
    )
    assert report["table_assets"][0]["rows"][0] == ["上海", "住宿", "800"]
    assert chunks[0].metadata["content_type"] == "table"
    assert chunks[0].metadata["row_start"] == 2
    assert chunks[0].metadata["cell_range"] == "A2:C3"


def test_table_query_filters_aggregates_and_blocks_writes():
    table = DocumentTable(
        id="t1",
        user_id="u1",
        kb_id="k1",
        document_id="d1",
        source="budget.csv",
        table_id="tbl_1",
        headers_json=json.dumps(["部门", "城市", "金额"], ensure_ascii=False),
        rows_json=json.dumps(
            [["研发", "上海", 800], ["研发", "北京", 900], ["销售", "上海", 1200]],
            ensure_ascii=False,
        ),
    )
    result = query_table(
        table,
        filters=[{"column": "部门", "op": "eq", "value": "研发"}],
        group_by=["城市"],
        metrics=[{"column": "金额", "agg": "sum"}],
    )
    assert result["row_count"] == 2
    assert sum(float(list(row.values())[-1]) for row in result["rows"]) == 1700
    with pytest.raises(TableQueryError):
        execute_sql(table, "DELETE FROM records")


def test_natural_language_table_query_rule_fallback_supports_grouped_sum():
    table = DocumentTable(
        id="t2",
        user_id="u1",
        kb_id="k1",
        document_id="d1",
        source="budget.csv",
        table_id="tbl_2",
        headers_json=json.dumps(["城市", "类别", "金额"], ensure_ascii=False),
        rows_json=json.dumps(
            [["上海", "住宿", 800], ["上海", "餐饮", 200], ["北京", "住宿", 900]],
            ensure_ascii=False,
        ),
    )
    result = natural_language_to_sql(table, "按城市汇总金额")
    assert result["method"] == "rules"
    assert result["row_count"] == 2
    assert "GROUP BY" in result["sql"]


def test_conflict_detection_flags_same_fact_with_different_amounts():
    conflicts = detect_conflicts(
        [
            {"source": "2025制度.md", "text": "一线城市住宿标准为800元/晚。"},
            {"source": "2026制度.md", "text": "一线城市住宿标准为1200元/晚。"},
        ]
    )
    assert conflicts
    values = {item["normalized"] for item in conflicts[0]["values"]}
    assert len(values) == 2
    assert conflicts[0]["source_count"] == 2
