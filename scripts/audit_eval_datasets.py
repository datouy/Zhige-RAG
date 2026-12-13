"""Validate evaluation suite schema, counts and holdout metadata."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MANIFEST = ROOT / "data" / "eval" / "manifest.json"


def _load_jsonl(path: Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path.name}:{line_number} 不是有效 JSON：{exc}") from exc
        if not isinstance(value, dict):
            raise ValueError(f"{path.name}:{line_number} 必须是 JSON 对象")
        rows.append(value)
    return rows


def audit_manifest(manifest_path: Path = DEFAULT_MANIFEST) -> Dict[str, Any]:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    reports = []
    all_ids: Dict[str, str] = {}
    for suite in manifest.get("suites") or []:
        path = (manifest_path.parent / str(suite["path"])).resolve()
        rows = _load_jsonl(path)
        if len(rows) < int(suite["minimum_samples"]):
            raise ValueError(
                f"{suite['name']} 只有 {len(rows)} 条，低于声明下限 {suite['minimum_samples']}"
            )
        versions = set()
        if suite.get("kind") == "decision":
            for index, row in enumerate(rows, 1):
                sample_id = str(row.get("id") or "").strip()
                question = str(row.get("question") or row.get("scenario") or "").strip()
                if not sample_id or not question:
                    raise ValueError(f"{path.name}:{index} 缺少 id 或 question/scenario")
                if sample_id in all_ids:
                    raise ValueError(f"重复样本 ID {sample_id}：{all_ids[sample_id]} / {path.name}")
                all_ids[sample_id] = path.name
                versions.add(str(row.get("dataset_version") or ""))
                if row.get("expected_risk") not in {"low", "medium", "high", "critical"}:
                    raise ValueError(f"{path.name}:{index} expected_risk 无效")
                if not row.get("expected_action_contains"):
                    raise ValueError(f"{path.name}:{index} 缺少 expected_action_contains")
            reports.append(
                {
                    "name": suite["name"],
                    "path": str(path.relative_to(ROOT)).replace("\\", "/"),
                    "samples": len(rows),
                    "answerable": 0,
                    "refusal": 0,
                    "hard": sum(1 for row in rows if str(row.get("difficulty")).lower() == "hard"),
                    "query_types": len({str(row.get("query_type") or "") for row in rows}),
                    "versions": sorted(versions),
                    "class": suite.get("class"),
                }
            )
            continue
        answerable = 0
        refusal = 0
        hard = 0
        types = set()
        for index, row in enumerate(rows, 1):
            sample_id = str(row.get("id") or "").strip()
            question = str(row.get("question") or "").strip()
            if not sample_id or not question:
                raise ValueError(f"{path.name}:{index} 缺少 id 或 question")
            if sample_id in all_ids:
                raise ValueError(f"重复样本 ID {sample_id}：{all_ids[sample_id]} / {path.name}")
            all_ids[sample_id] = path.name
            versions.add(str(row.get("dataset_version") or ""))
            query_type = str(row.get("query_type") or "").strip()
            if not query_type:
                raise ValueError(f"{path.name}:{index} 缺少 query_type")
            types.add(query_type)
            expect_refusal = bool(row.get("expect_refusal"))
            evidence = row.get("expected_evidence") or []
            if expect_refusal:
                refusal += 1
                if evidence or row.get("expected_sources"):
                    raise ValueError(f"{path.name}:{index} 拒答样本不应带金标证据")
            else:
                answerable += 1
                if not evidence:
                    raise ValueError(f"{path.name}:{index} 可回答样本缺少 expected_evidence")
            if str(row.get("difficulty") or "").lower() == "hard":
                hard += 1
        reports.append(
            {
                "name": suite["name"],
                "path": str(path.relative_to(ROOT)).replace("\\", "/"),
                "samples": len(rows),
                "answerable": answerable,
                "refusal": refusal,
                "hard": hard,
                "query_types": len(types),
                "versions": sorted(versions),
                "class": suite.get("class"),
            }
        )
    return {"status": "ok", "suites": reports, "unique_sample_ids": len(all_ids)}


def main() -> int:
    parser = argparse.ArgumentParser(description="审计评测数据集与清单")
    parser.add_argument("--manifest", default=str(DEFAULT_MANIFEST))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    report = audit_manifest(Path(args.manifest))
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        for suite in report["suites"]:
            print(
                f"{suite['name']}: {suite['samples']} samples, "
                f"{suite['answerable']} answerable, {suite['hard']} hard, "
                f"{suite['refusal']} refusal"
            )
        print(f"OK: {report['unique_sample_ids']} unique IDs")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
