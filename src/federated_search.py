"""Cross-knowledge-base retrieval with reciprocal-rank fusion and dedupe."""
from __future__ import annotations

import hashlib
import re
from typing import Any, Dict, Iterable, List, Sequence

from src.vector_store import Hit

_SPACE_RE = re.compile(r"\s+")


def _dedupe_key(text: str) -> str:
    normalised = _SPACE_RE.sub(" ", str(text or "")).strip().casefold()
    return hashlib.sha256(normalised.encode("utf-8")).hexdigest()


def fuse_federated_hits(
    ranked_lists: Sequence[Sequence[Hit]],
    *,
    limit: int,
    rrf_k: int = 60,
) -> List[Hit]:
    """Fuse per-KB rankings and collapse identical content.

    Each list represents one independently ranked knowledge base. Scores from
    different collections are not comparable, so only rank position contributes
    to fusion. Duplicate text is returned once with all source KB ids retained
    in metadata for transparency.
    """
    scores: Dict[str, float] = {}
    best_hit: Dict[str, Hit] = {}
    best_raw: Dict[str, float] = {}
    matches: Dict[str, int] = {}
    duplicate_kbs: Dict[str, List[str]] = {}
    duplicate_count: Dict[str, int] = {}

    for hits in ranked_lists:
        seen_in_list: set[str] = set()
        for rank, hit in enumerate(hits):
            key = _dedupe_key(hit.text)
            if key in seen_in_list:
                continue
            seen_in_list.add(key)
            scores[key] = scores.get(key, 0.0) + 1.0 / (max(1, rrf_k) + rank + 1)
            matches[key] = matches.get(key, 0) + 1
            duplicate_count[key] = duplicate_count.get(key, 0) + 1
            kb_id = str((hit.metadata or {}).get("kb_id") or "")
            if kb_id:
                bucket = duplicate_kbs.setdefault(key, [])
                if kb_id not in bucket:
                    bucket.append(kb_id)
            if key not in best_hit or float(hit.score or 0.0) > best_raw.get(key, float("-inf")):
                best_hit[key] = hit
                best_raw[key] = float(hit.score or 0.0)

    ranked_keys = sorted(
        scores,
        key=lambda key: (-scores[key], -best_raw.get(key, 0.0), key),
    )[: max(1, int(limit))]
    fused: List[Hit] = []
    for rank, key in enumerate(ranked_keys):
        hit = best_hit[key]
        metadata = dict(hit.metadata or {})
        metadata.update(
            {
                "_federated_rank": rank + 1,
                "_federated_rrf_score": round(scores[key], 8),
                "_federated_match_count": matches[key],
                "_raw_score": hit.score,
                "_duplicate_count": duplicate_count[key],
                "_duplicate_kb_ids": list(duplicate_kbs.get(key, [])),
            }
        )
        fused.append(
            Hit(
                id=hit.id,
                text=hit.text,
                score=float(scores[key]),
                metadata=metadata,
            )
        )
    return fused


def annotate_kb(hits: Iterable[Hit], kb: Dict[str, Any]) -> List[Hit]:
    annotated: List[Hit] = []
    for hit in hits:
        metadata = dict(hit.metadata or {})
        metadata.update(
            {
                "kb_id": kb.get("id"),
                "kb_name": kb.get("name"),
                "kb_owner_id": kb.get("owner_id"),
                "_kb_retrieval_score": hit.score,
            }
        )
        annotated.append(Hit(id=hit.id, text=hit.text, score=hit.score, metadata=metadata))
    return annotated


__all__ = ["annotate_kb", "fuse_federated_hits"]
