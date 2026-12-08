"""Pure retrieval helpers kept independent from the RAG pipeline orchestrator."""
from __future__ import annotations

from typing import Dict, List
import re

from .vector_store import Hit


class RetrievalUnavailableError(RuntimeError):
    """The retrieval backend failed; this is not an empty-result condition."""


_CROSS_SOURCE_QUERY_RE = re.compile(
    r"一致|相同|不同|区别|差异|对比|比较|分别|各自|两者|双方|"
    r"与.{0,30}是否|和.{0,30}是否"
)
_SOURCE_DIVERSITY_MIN_RAW_RATIO = 0.85


def rrf_fuse_hits(ranked_lists: List[List[Hit]], limit: int) -> List[Hit]:
    """Fuse multiple ranked hit lists with reciprocal-rank fusion."""
    rrf_k = 60
    rrf: Dict[str, float] = {}
    by_id: Dict[str, Hit] = {}
    matches: Dict[str, int] = {}
    for hits in ranked_lists:
        for rank, hit in enumerate(hits):
            rrf[hit.id] = rrf.get(hit.id, 0.0) + 1.0 / (rrf_k + rank + 1)
            matches[hit.id] = matches.get(hit.id, 0) + 1
            previous = by_id.get(hit.id)
            if previous is None or hit.score > previous.score:
                by_id[hit.id] = hit
    fused_ids = sorted(rrf, key=lambda chunk_id: -rrf[chunk_id])[: max(1, int(limit))]
    fused: List[Hit] = []
    for rank, chunk_id in enumerate(fused_ids):
        hit = by_id.get(chunk_id)
        if hit is None:
            continue
        metadata = dict(hit.metadata or {})
        metadata["_fusion_rank"] = rank
        metadata["_fusion_score"] = float(rrf[chunk_id])
        metadata["_variant_match_count"] = matches.get(chunk_id, 0)
        fused.append(
            Hit(id=hit.id, text=hit.text, score=hit.score, metadata=metadata)
        )
    return fused


def order_hits_by_position(hits: List[Hit]) -> List[Hit]:
    """Order chunks by source first appearance, then by chunk index."""
    if len(hits) <= 1:
        return list(hits)
    groups: Dict[str, List[Hit]] = {}
    for hit in hits:
        source = str((hit.metadata or {}).get("source") or "")
        groups.setdefault(source, []).append(hit)
    ordered: List[Hit] = []
    for members in groups.values():
        indices: List[int] = []
        for hit in members:
            try:
                indices.append(int((hit.metadata or {}).get("chunk_index")))
            except (TypeError, ValueError):
                indices = []
                break
        if indices and len(indices) == len(members):
            members = [
                member
                for _, member in sorted(
                    zip(indices, members), key=lambda pair: pair[0]
                )
            ]
        ordered.extend(members)
    return ordered


def allocate_context_budget(sizes: List[int], max_chars: int) -> List[int]:
    """Share a character budget, reclaiming unused room for long chunks."""
    count = len(sizes)
    if count == 0:
        return []
    if max_chars <= 0 or sum(sizes) <= max_chars:
        return list(sizes)
    share = max_chars / count
    allowance = [min(float(size), share) for size in sizes]
    leftover = max_chars - sum(allowance)
    for index in range(count):
        if leftover <= 0:
            break
        room = sizes[index] - allowance[index]
        if room <= 0:
            continue
        extra = min(room, leftover)
        allowance[index] += extra
        leftover -= extra
    return [max(1, int(value)) if value > 0 else 0 for value in allowance]


def preserve_source_diversity(
    query: str,
    ranked: List[Hit],
    reranked_candidates: List[Hit],
    raw_hits: List[Hit],
    top_n: int,
) -> List[Hit]:
    """Keep one strong secondary source for comparison questions."""
    output = list(ranked[:top_n])
    if not _CROSS_SOURCE_QUERY_RE.search(query or "") or len(output) >= top_n:
        return output
    sources = {
        str((hit.metadata or {}).get("source") or "")
        for hit in output
        if (hit.metadata or {}).get("source")
    }
    if len(sources) >= 2 or not raw_hits:
        return output
    best_raw = max(float(hit.score or 0.0) for hit in raw_hits)
    if best_raw <= 0:
        return output
    reranked_by_id = {hit.id: hit for hit in reranked_candidates}
    candidates_by_source: Dict[str, tuple[float, Hit]] = {}
    for hit in raw_hits:
        source = str((hit.metadata or {}).get("source") or "")
        if not source or source in sources:
            continue
        ratio = float(hit.score or 0.0) / best_raw
        if ratio >= _SOURCE_DIVERSITY_MIN_RAW_RATIO:
            previous = candidates_by_source.get(source)
            if previous is None or ratio > previous[0]:
                candidates_by_source[source] = (ratio, hit)
    for _, raw_candidate in sorted(
        candidates_by_source.values(), key=lambda item: -item[0]
    ):
        source = str((raw_candidate.metadata or {}).get("source") or "")
        if not source or source in sources:
            continue
        candidate = reranked_by_id.get(raw_candidate.id, raw_candidate)
        output.append(
            Hit(
                id=candidate.id,
                text=candidate.text,
                score=float(candidate.score),
                metadata={
                    **(candidate.metadata or {}),
                    "_source_diversity_guard": True,
                },
            )
        )
        sources.add(source)
        if len(sources) >= 2:
            break
    return output[:top_n]
