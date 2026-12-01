#!/usr/bin/env python
"""Turn pytest JUnit failures into actionable GitHub Actions annotations."""
from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def _message(node: ET.Element | None) -> str:
    if node is None:
        return ""
    attribute = str(node.get("message") or "").strip()
    text = " ".join(part.strip() for part in node.itertext() if part.strip())
    if attribute and attribute not in text:
        text = f"{attribute}\n{text}".strip()
    return text[:1800]


def main() -> int:
    junit = Path(sys.argv[1] if len(sys.argv) > 1 else "test-results/pytest.xml")
    log_path = Path(sys.argv[2] if len(sys.argv) > 2 else "pytest.log")
    if not junit.is_file():
        print(f"::error title=pytest::JUnit report missing: {junit}")
        found = 0
    else:
        root = ET.parse(junit).getroot()
        found = 0
        for case in root.iter("testcase"):
            failure = case.find("failure")
            if failure is None:
                failure = case.find("error")
            if failure is None:
                continue
            found += 1
            name = "::".join(
                item for item in (case.get("classname"), case.get("name")) if item
            )
            print(f"::error title=pytest {name}::{_message(failure)}")
    if not found:
        root = ET.parse(junit).getroot() if junit.is_file() else None
        total = root.get("tests", "?") if root is not None else "?"
        failures = root.get("failures", "?") if root is not None else "?"
        errors = root.get("errors", "?") if root is not None else "?"
        print(
            "::error title=pytest::No individual testcase failed; "
            f"tests={total}, failures={failures}, errors={errors}. Check the coverage gate and prior log."
        )
        if log_path.is_file():
            lines = [line.strip() for line in log_path.read_text(errors="replace").splitlines() if line.strip()]
            keywords = (
                "FAILED",
                "ERROR",
                "Traceback",
                "Segmentation",
                "Aborted",
                "Killed",
                "coverage",
                "Coverage",
            )
            important = [line for line in lines if any(word in line for word in keywords)]
            detail = " | ".join((important or lines)[-8:])[:1800]
            if detail:
                print(f"::error title=pytest log tail::{detail}")
    elif log_path.is_file():
        lines = [line.strip() for line in log_path.read_text(errors="replace").splitlines() if line.strip()]
        detail = " | ".join(lines[-8:])[:1800]
        if detail:
            print(f"::error title=pytest log tail::{detail}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
