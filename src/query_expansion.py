"""Rule-based query expansion for comparisons, enumerations and multi-hop asks."""
from __future__ import annotations

import re
from typing import List


_LIST_SPLIT_RE = re.compile(r"\s*(?:、|以及|和|与|及|/|\|)\s*")
_DISTRIBUTE_RE = re.compile(r"(?P<prefix>.{2,120}?)(?P<marker>分别|各自)(?P<suffix>.{2,100})")
_COMPARE_RE = re.compile(r"区别|差异|异同|比较|对比|相比|有什么不同")
_QUESTION_HINT_RE = re.compile(r"什么|多少|哪|如何|怎么|是否|几|条件|流程|规则|标准|时限")


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip(" ，,；;？?")


def _unique(values: List[str], max_variants: int) -> List[str]:
    output: List[str] = []
    seen: set[str] = set()
    for value in values:
        cleaned = _clean(value)
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        output.append(cleaned)
        if len(output) >= max_variants:
            break
    return output


def _split_list(value: str) -> List[str]:
    parts = [_clean(part) for part in _LIST_SPLIT_RE.split(value)]
    return [part for part in parts if len(part) >= 2]


def rule_based_query_variants(query: str, max_variants: int = 5) -> List[str]:
    """Expand compound Chinese questions without requiring a generative model.

    The original query always stays first. Added variants target the explicit
    subjects of ``分别/各自`` questions and the two sides of comparisons, plus
    independent clauses separated by semicolons or strong conjunctions.
    """
    original = _clean(query)
    if not original or max_variants <= 1:
        return [original] if original else []
    variants: List[str] = [original]

    distribute = _DISTRIBUTE_RE.search(original)
    if distribute:
        subjects = _split_list(distribute.group("prefix"))
        suffix = _clean(distribute.group("suffix"))
        if len(subjects) >= 2 and len(suffix) >= 2:
            variants.extend(f"{subject}{suffix}" for subject in subjects)

    if _COMPARE_RE.search(original) and len(variants) == 1:
        compare = re.search(
            r"^(?P<left>.{1,50}?)(?:和|与|跟)(?P<right>.{1,50}?)(?:有什么|有何|的)?"
            r"(?:区别|差异|异同|不同)",
            original,
        )
        if compare:
            left = _clean(compare.group("left"))
            right = _clean(compare.group("right"))
            variants.extend(
                [
                    f"{left}的定义、规则和适用条件",
                    f"{right}的定义、规则和适用条件",
                    f"{left} {right} 对比 区别",
                ]
            )

    clauses = [
        _clean(part)
        for part in re.split(r"[；;]|，(?=(?:同时|并且|另外|还要|以及))", original)
    ]
    if len(clauses) >= 2 and all(_QUESTION_HINT_RE.search(part) for part in clauses):
        variants.extend(clauses)

    return _unique(variants, max_variants)
