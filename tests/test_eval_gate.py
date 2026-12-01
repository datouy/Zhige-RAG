from __future__ import annotations

import sqlite3

from scripts.evaluate import (
    _build_arg_parser,
    check_thresholds,
    expected_source_coverage,
    resolve_eval_collection,
)


def test_eval_source_coverage_mismatch_is_a_hard_gate():
    args = _build_arg_parser().parse_args(["--fail-on-source-mismatch"])
    coverage = expected_source_coverage(
        [
            {
                "question": "一线城市住宿标准是多少？",
                "expected_sources": ["员工手册.md"],
            }
        ],
        ["其他资料.md"],
    )
    failures = check_thresholds(
        {"samples": 1, "dataset_source_coverage": coverage}, args
    )

    assert coverage["coverage"] == 0.0
    assert any("missing source" in failure for failure in failures)


def test_eval_source_coverage_mismatch_can_be_diagnostic_only():
    args = _build_arg_parser().parse_args([])
    failures = check_thresholds(
        {
            "samples": 1,
            "dataset_source_coverage": {
                "expected": 1,
                "present": 0,
                "missing_sources": ["员工手册.md"],
                "coverage": 0.0,
            },
        },
        args,
    )

    assert failures == []


def test_resolve_eval_collection_by_name(tmp_path, monkeypatch):
    db_path = tmp_path / "users.db"
    con = sqlite3.connect(db_path)
    try:
        con.execute(
            """
            CREATE TABLE knowledge_bases (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                name TEXT NOT NULL,
                collection_name TEXT NOT NULL,
                is_default INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """
        )
        con.execute(
            "INSERT INTO knowledge_bases VALUES (?, ?, ?, ?, ?, ?)",
            (
                "kb-default",
                "00000000-0000-0000-0000-000000000001",
                "默认知识库",
                "default_collection",
                1,
                "2026-01-01",
            ),
        )
        con.execute(
            "INSERT INTO knowledge_bases VALUES (?, ?, ?, ?, ?, ?)",
            (
                "kb-eval",
                "00000000-0000-0000-0000-000000000001",
                "可信问答示例（评测）",
                "eval_collection",
                0,
                "2026-01-02",
            ),
        )
        con.commit()
    finally:
        con.close()

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("DB_PATH", str(db_path))
    assert resolve_eval_collection(kb_name="可信问答示例（评测）") == "eval_collection"
    assert resolve_eval_collection() == "default_collection"
