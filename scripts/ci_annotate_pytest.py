#!/usr/bin/env python
"""Turn pytest JUnit failures into actionable GitHub Actions annotations."""
from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def _message(node: ET.Element | None) -> str:
    if node is None:
        return ""
    text = " ".join(part.strip() for part in node.itertext() if part.strip())
    return text[:1800]


def main() -> int:
    junit = Path(sys.argv[1] if len(sys.argv) > 1 else "test-results/pytest.xml")
    if not junit.is_file():
        print(f"::error title=pytest::JUnit report missing: {junit}")
        return 0
    root = ET.parse(junit).getroot()
    found = 0
    for case in root.iter("testcase"):
        failure = case.find("failure") or case.find("error")
        if failure is None:
            continue
        found += 1
        name = "::".join(
            item for item in (case.get("classname"), case.get("name")) if item
        )
        print(f"::error title=pytest {name}::{_message(failure)}")
    if not found:
        total = root.get("tests", "?")
        failures = root.get("failures", "?")
        errors = root.get("errors", "?")
        print(
            "::error title=pytest::No individual testcase failed; "
            f"tests={total}, failures={failures}, errors={errors}. Check the coverage gate and prior log."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
