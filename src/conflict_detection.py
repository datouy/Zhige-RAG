"""Deterministic conflict detection for dates, money, percentages and quantities.

The detector deliberately focuses on comparable fact statements rather than
free-form semantic disagreement. It normalizes the sentence skeleton around a
numeric value and reports distinct values for the same skeleton across sources.
This provides a high-precision warning without an extra model call.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Iterable, List, Optional

_DATE_RE = re.compile(
    r"(?:19|20)\d{2}\s*(?:[-/.年]\s*\d{1,2})(?:\s*[-/.月]\s*\d{1,2}\s*日?)?"
)
_MONEY_RE = re.compile(
    r"(?:人民币|RMB|CNY|¥|￥)?\s*\d[\d,]*(?:\.\d+)?\s*(?:亿元|万元|千元|元|美元|欧元|万|亿)"
    r"(?:\s*[/／]\s*(?:晚|天|人|月|年|次|份))?",
    re.IGNORECASE,
)
_PERCENT_RE = re.compile(r"\d+(?:\.\d+)?\s*[%％]")
_NUMBER_WITH_UNIT_RE = re.compile(
    r"\d[\d,]*(?:\.\d+)?\s*(?:个工作日|工作日|自然日|小时|分钟|人|次|份|页|天|年|月|周|台|件|套|项)"
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?；;\n])|\n+")
_SPACE_RE = re.compile(r"\s+")
_NUMBER_TOKEN_RE = re.compile(
    _DATE_RE.pattern + "|" + _MONEY_RE.pattern + "|" + _PERCENT_RE.pattern + "|" + _NUMBER_WITH_UNIT_RE.pattern,
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Fact:
    source: str
    text: str
    skeleton: str
    value: str
    value_type: str
    page: Any = None
    kb_id: Optional[str] = None
    kb_name: Optional[str] = None
    chunk_id: Optional[str] = None


def _normalise_value(value: str, value_type: str) -> str:
    raw = _SPACE_RE.sub("", value).lower().replace("，", ",")
    if value_type == "date":
        return re.sub(r"[年月/.]", "-", raw).rstrip("日")
    match = re.search(r"[-+]?\d[\d,]*(?:\.\d+)?", raw)
    if not match:
        return raw
    numeric = match.group(0).replace(",", "")
    try:
        number = Decimal(numeric)
    except InvalidOperation:
        return raw
    suffix = raw[match.end():]
    if suffix.startswith("万元"):
        number *= Decimal(10000)
        suffix = "元" + suffix[2:]
    elif suffix.startswith("亿元"):
        number *= Decimal(100000000)
        suffix = "元" + suffix[2:]
    elif suffix.startswith("万"):
        number *= Decimal(10000)
    elif suffix.startswith("亿"):
        number *= Decimal(100000000)
    normal = format(number.normalize(), "f")
    return normal + suffix


def _value_type(value: str) -> str:
    if _DATE_RE.fullmatch(value.strip()):
        return "date"
    if _PERCENT_RE.fullmatch(value.strip()):
        return "percentage"
    if _MONEY_RE.fullmatch(value.strip()):
        return "money"
    return "quantity"


def _skeleton(sentence: str, value: str) -> str:
    raw = sentence.replace(value, "<值>")
    raw = re.sub(r"[“”‘’\"']", "", raw)
    raw = re.sub(r"[，,。！？!?；;：:\s]+", "", raw)
    # Keep a stable local context around the value instead of comparing whole
    # boilerplate sentences. This catches versions that add a citation prefix.
    marker = raw.find("<值>")
    if marker >= 0:
        left = raw[max(0, marker - 24):marker]
        right = raw[marker + 3:marker + 27]
        raw = left + "<值>" + right
    return raw.casefold()


def extract_facts(item: Any) -> List[Fact]:
    if isinstance(item, dict):
        metadata = dict(item.get("metadata") or {})
        text = str(item.get("text") or item.get("snippet") or metadata.get("text") or "")
        source = str(item.get("source") or metadata.get("source") or "未知来源")
        page = item.get("page", metadata.get("page"))
        kb_id = item.get("kb_id") or metadata.get("kb_id")
        kb_name = item.get("kb_name") or metadata.get("kb_name")
        chunk_id = item.get("chunk_id") or metadata.get("chunk_id") or item.get("id")
    else:
        metadata = dict(getattr(item, "metadata", {}) or {})
        text = str(getattr(item, "text", "") or "")
        source = str(metadata.get("source") or "未知来源")
        page = metadata.get("page")
        kb_id = metadata.get("kb_id")
        kb_name = metadata.get("kb_name")
        chunk_id = getattr(item, "id", None)
    facts: List[Fact] = []
    for sentence in _SENTENCE_SPLIT_RE.split(text):
        clean = _SPACE_RE.sub(" ", sentence).strip()
        if len(clean) < 5:
            continue
        values = [match.group(0).strip() for match in _NUMBER_TOKEN_RE.finditer(clean)]
        for value in values:
            kind = _value_type(value)
            facts.append(
                Fact(
                    source=source,
                    text=clean[:600],
                    skeleton=_skeleton(clean, value),
                    value=value,
                    value_type=kind,
                    page=page,
                    kb_id=kb_id,
                    kb_name=kb_name,
                    chunk_id=chunk_id,
                )
            )
    return facts


def detect_conflicts(items: Iterable[Any], *, max_conflicts: int = 20) -> List[Dict[str, Any]]:
    facts: List[Fact] = []
    for item in items:
        facts.extend(extract_facts(item))
    groups: Dict[tuple[str, str], List[Fact]] = {}
    for fact in facts:
        groups.setdefault((fact.skeleton, fact.value_type), []).append(fact)

    conflicts: List[Dict[str, Any]] = []
    for (skeleton, value_type), members in groups.items():
        if not skeleton or len(members) < 2:
            continue
        value_groups: Dict[str, List[Fact]] = {}
        for fact in members:
            normal = _normalise_value(fact.value, value_type)
            value_groups.setdefault(normal, []).append(fact)
        if len(value_groups) < 2:
            continue
        # Require evidence from at least two sources/knowledge bases. Two
        # different numbers in one chunk are usually not a document conflict.
        evidence_keys = {
            (fact.source, str(fact.kb_id or ""))
            for fact in members
        }
        if len(evidence_keys) < 2:
            continue
        values = []
        for normalized, group in value_groups.items():
            first = group[0]
            values.append(
                {
                    "value": first.value,
                    "normalized": normalized,
                    "sources": [
                        {
                            "source": fact.source,
                            "page": fact.page,
                            "kb_id": fact.kb_id,
                            "kb_name": fact.kb_name,
                            "chunk_id": fact.chunk_id,
                            "text": fact.text,
                        }
                        for fact in group[:8]
                    ],
                }
            )
        conflicts.append(
            {
                "type": value_type,
                "message": "不同资料对同一事实给出了不同数值，请确认适用版本。",
                "fact_pattern": skeleton,
                "values": values,
                "source_count": len({fact.source for fact in members}),
                "severity": "warning",
            }
        )
        if len(conflicts) >= max_conflicts:
            break
    conflicts.sort(key=lambda item: (-item["source_count"], item["type"]))
    return conflicts


__all__ = ["extract_facts", "detect_conflicts"]
