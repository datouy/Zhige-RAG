"""Validate the declarative four-level company operating model."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.company_operating_model import MODEL_PATH, load_company_model, validate_company_model


def main() -> int:
    parser = argparse.ArgumentParser(description="校验四层公司架构、汇报线和任务流转")
    parser.add_argument("model", nargs="?", default=str(MODEL_PATH))
    parser.add_argument("--json", action="store_true", help="输出机器可读校验报告")
    args = parser.parse_args()
    model = load_company_model(Path(args.model))
    report = validate_company_model(model)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"公司模型：{report['company']}")
        print(f"部门数量：{report['department_count']}")
        print(
            "岗位数量："
            f"决策层 {report['role_counts']['decision']}，"
            f"高层 {report['role_counts']['executive']}，"
            f"中层 {report['role_counts']['middle']}，"
            f"基层 {report['role_counts']['worker']}"
        )
        print(f"流程阶段：{report['stage_count']}，转换：{report['transition_count']}")
        for item in report["warnings"]:
            print(f"警告：{item}")
        if report["errors"]:
            print("校验失败：", file=sys.stderr)
            for item in report["errors"]:
                print(f"- {item}", file=sys.stderr)
        else:
            print("校验结果：通过")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
