"""Qdrant vector store adapter with the same retrieval contract as Chroma."""
from __future__ import annotations

import hashlib
import re
import uuid
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .utils import get_logger
from .vector_store import (
    BaseVectorStore,
    Hit,
    VectorStoreHealthError,
    _chunk_storage_id,
    _metadata_matches,
)

logger = get_logger("vector_store_qdrant")
_POINT_NAMESPACE = uuid.UUID("70f68e54-ec8a-4bd2-943b-5f75a221244f")


def _safe_collection_name(value: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_-]", "-", str(value or "zhige")).strip("-_")
    digest = hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()[:8]
    return f"{(safe or 'zhige')[:56]}-{digest}"


def _point_id(chunk_id: str) -> str:
    return str(uuid.uuid5(_POINT_NAMESPACE, str(chunk_id)))


def _filter(where: Optional[Dict[str, Any]]) -> Any:
    if not where:
        return None
    try:
        from qdrant_client import models
    except ImportError as exc:  # pragma: no cover
        raise VectorStoreHealthError("Qdrant 后端需要安装 qdrant-client") from exc

    def condition(key: str, value: Any) -> Any:
        payload_key = "acl_tags" if key == "acl" else f"metadata.{key}"
        if not isinstance(value, dict):
            return models.FieldCondition(
                key=payload_key,
                match=models.MatchValue(value=value),
            )
        operator, operand = next(iter(value.items()))
        if operator in {"$eq", "$in", "$contains_any"}:
            if operator == "$eq":
                match = models.MatchValue(value=operand)
            else:
                if not isinstance(operand, (list, tuple, set)):
                    raise ValueError(f"Qdrant 不支持的过滤值: {key}={value!r}")
                match = models.MatchAny(any=list(map(str, operand)))
            return models.FieldCondition(key=payload_key, match=match)
        if operator == "$ne":
            return models.FieldCondition(
                key=payload_key,
                match=models.MatchExcept(**{"except": [operand]}),
            )
        raise ValueError(f"Qdrant 暂不支持过滤算子: {operator}")

    if len(where) == 1 and "$and" in where:
        conditions = [_filter(item) for item in where["$and"] or []]
        return models.Filter(must=[item for item in conditions if item is not None])
    if len(where) == 1 and "$or" in where:
        conditions = [_filter(item) for item in where["$or"] or []]
        return models.Filter(should=[item for item in conditions if item is not None])
    return models.Filter(must=[condition(key, value) for key, value in where.items()])


class QdrantStore(BaseVectorStore):
    """Qdrant REST/local adapter with deterministic chunk point IDs."""

    def __init__(
        self,
        url: str = "",
        api_key: str = "",
        collection_name: str = "chinese_rag_kb",
        embedding_model: Any = None,
        distance_fn: str = "cosine",
        dim: int = 0,
        client: Any = None,
        **kwargs: Any,
    ) -> None:
        try:
            from qdrant_client import QdrantClient
        except ImportError as exc:  # pragma: no cover
            raise VectorStoreHealthError("Qdrant 后端需要安装 qdrant-client") from exc
        if client is None and not url:
            raise VectorStoreHealthError("backend=qdrant 但未配置 qdrant_url")
        self.collection_name = _safe_collection_name(collection_name)
        self.embedding_model = embedding_model
        self.distance_fn = str(distance_fn or "cosine").lower()
        if self.distance_fn not in {"cosine", "l2", "ip"}:
            raise ValueError(f"不支持的 Qdrant 距离函数: {distance_fn}")
        self.dim = int(
            dim
            or getattr(embedding_model, "dim", 0)
            or getattr(embedding_model, "dimension", 0)
            or 0
        )
        if not self.dim:
            raise VectorStoreHealthError("Qdrant 无法确定 embedding 维度")
        location = ":memory:" if url == ":memory:" else None
        self.client = client or QdrantClient(
            location=location,
            url=None if location else url,
            api_key=api_key or None,
            prefer_grpc=bool(kwargs.get("prefer_grpc", False)),
            timeout=int(float(kwargs.get("timeout", 30.0) or 30.0)),
        )
        self._ensure_collection()

    def _models(self):
        from qdrant_client import models

        return models

    def _ensure_collection(self) -> None:
        if self.client.collection_exists(self.collection_name):
            return
        models = self._models()
        distance = {
            "cosine": models.Distance.COSINE,
            "l2": models.Distance.EUCLID,
            "ip": models.Distance.DOT,
        }[self.distance_fn]
        self.client.create_collection(
            collection_name=self.collection_name,
            vectors_config=models.VectorParams(size=self.dim, distance=distance),
        )

    def _embed(self, texts: Sequence[str], batch_size: int = 128) -> List[List[float]]:
        if self.embedding_model is None:
            raise RuntimeError("Qdrant 写入或查询需要 embedding 模型")
        encoded = self.embedding_model.encode(list(texts), batch_size=batch_size)
        if hasattr(encoded, "tolist"):
            encoded = encoded.tolist()
        return [[float(value) for value in vector] for vector in encoded]

    def _chunk_rows(
        self,
        chunks: Sequence[Any],
        embeddings: Optional[Sequence[Sequence[float]]] = None,
        batch_size: int = 128,
    ) -> List[Tuple[str, str, Dict[str, Any], List[float]]]:
        unique: Dict[str, Tuple[str, Dict[str, Any]]] = {}
        for chunk in chunks:
            metadata = dict(chunk.metadata or {})
            source = str(metadata.get("source") or metadata.get("filepath") or "unknown")
            page = int(metadata.get("page") or 1)
            chunk_id = _chunk_storage_id(source, page, chunk.index, metadata)
            metadata.setdefault("chunk_index", int(chunk.index or 0))
            unique[chunk_id] = (str(chunk.text or ""), metadata)
        ids = list(unique)
        texts = [unique[item][0] for item in ids]
        vectors = (
            [[float(value) for value in vector] for vector in embeddings]
            if embeddings is not None
            else self._embed(texts, batch_size=batch_size)
        )
        if len(vectors) != len(ids):
            raise ValueError("Qdrant embeddings 数量与分块数量不一致")
        return [
            (chunk_id, unique[chunk_id][0], unique[chunk_id][1], vectors[index])
            for index, chunk_id in enumerate(ids)
        ]

    @staticmethod
    def _chunk_ids(chunks: Sequence[Any]) -> set[str]:
        ids: set[str] = set()
        for chunk in chunks:
            metadata = dict(chunk.metadata or {})
            source = str(metadata.get("source") or metadata.get("filepath") or "unknown")
            page = int(metadata.get("page") or 1)
            ids.add(_chunk_storage_id(source, page, chunk.index, metadata))
        return ids

    def _upsert_rows(
        self,
        rows: Sequence[Tuple[str, str, Dict[str, Any], List[float]]],
        batch_size: int = 128,
    ) -> int:
        models = self._models()
        total = 0
        for start in range(0, len(rows), batch_size):
            batch = rows[start : start + batch_size]
            self.client.upsert(
                collection_name=self.collection_name,
                wait=True,
                points=[
                    models.PointStruct(
                        id=_point_id(chunk_id),
                        vector=vector,
                        payload={
                            "chunk_id": chunk_id,
                            "text": text,
                            "metadata": metadata,
                            "acl_tags": str(metadata.get("acl") or "").split(","),
                        },
                    )
                    for chunk_id, text, metadata, vector in batch
                ],
            )
            total += len(batch)
        return total

    def add_chunks(
        self,
        chunks: Sequence[Any],
        embeddings: Optional[Sequence[Sequence[float]]] = None,
        batch_size: int = 128,
    ) -> int:
        rows = self._chunk_rows(chunks, embeddings, batch_size)
        return self._upsert_rows(rows, batch_size)

    def _scroll(
        self,
        *,
        where: Optional[Dict[str, Any]] = None,
        source: str = "",
        limit: int = 10000,
        with_vectors: bool = False,
    ) -> List[Any]:
        query_filter = _filter(where)
        if source:
            models = self._models()
            source_filter = models.Filter(
                must=[
                    models.FieldCondition(
                        key="metadata.source",
                        match=models.MatchValue(value=source),
                    )
                ]
            )
            if query_filter is None:
                query_filter = source_filter
            else:
                query_filter = models.Filter(must=[query_filter, source_filter])
        points, _next = self.client.scroll(
            collection_name=self.collection_name,
            scroll_filter=query_filter,
            limit=limit,
            with_payload=True,
            with_vectors=with_vectors,
        )
        return list(points)

    def _hit(self, point: Any, score: float = 0.0) -> Hit:
        payload = dict(getattr(point, "payload", None) or {})
        return Hit(
            id=str(payload.get("chunk_id") or point.id),
            text=str(payload.get("text") or ""),
            score=float(score),
            metadata=dict(payload.get("metadata") or {}),
        )

    def query(
        self,
        query_text: str,
        top_k: int = 5,
        where=None,
        score_threshold: float = 0.0,
        keyword_query: Optional[str] = None,
    ) -> List[Hit]:
        del keyword_query  # Qdrant sparse hybrid is a deployment option; vector recall remains correct.
        vector = self._embed([query_text])[0]
        response = self.client.query_points(
            collection_name=self.collection_name,
            query=vector,
            query_filter=_filter(where),
            limit=max(64, top_k * 10),
            with_payload=True,
        )
        hits = [
            self._hit(point, float(point.score))
            for point in response.points
            if float(point.score) >= score_threshold
            and _metadata_matches(dict((point.payload or {}).get("metadata") or {}), where)
        ]
        return hits[:top_k]

    def query_batch(self, query_texts: Sequence[str], top_k: int = 5, where=None, **kwargs) -> List[List[Hit]]:
        return [self.query(text, top_k=top_k, where=where, **kwargs) for text in query_texts]

    def get_source_chunks(
        self, source: str, *, where=None, limit: int = 10000, offset: int = 0
    ) -> List[Hit]:
        hits = [self._hit(point) for point in self._scroll(source=source, where=where, limit=limit + offset)]
        hits.sort(key=lambda hit: int(hit.metadata.get("chunk_index", 0) or 0))
        return hits[offset : offset + limit]

    def get_by_source(self, source: str, where: Optional[Dict[str, Any]] = None) -> List[Hit]:
        return self.get_source_chunks(source, where=where)

    def get_by_sources(
        self, sources: List[str], where: Optional[Dict[str, Any]] = None
    ) -> Dict[str, List[Hit]]:
        return {
            source: self.get_by_source(source, where)
            for source in sources
            if source
        }

    def get_chunk(self, chunk_id: str, where: Optional[Dict[str, Any]] = None) -> Optional[Hit]:
        points = self.client.retrieve(
            collection_name=self.collection_name,
            ids=[_point_id(chunk_id)],
            with_payload=True,
            with_vectors=False,
        )
        if not points:
            return None
        hit = self._hit(points[0])
        if where and not _metadata_matches(hit.metadata, where):
            return None
        return hit

    def replace_chunks_for_sources(
        self, chunks: Sequence[Any], sources: Sequence[str], on_commit=None
    ) -> int:
        source_set = sorted({str(source) for source in sources if source})
        if not source_set:
            raise ValueError("replace_chunks_for_sources 需要至少一个 source")
        old_points = [
            point
            for source in source_set
            for point in self._scroll(source=source, limit=10000, with_vectors=True)
        ]
        old_payloads = [dict(point.payload or {}) for point in old_points]
        old_vectors = [list(point.vector or []) for point in old_points]
        try:
            inserted = self.add_chunks(chunks)
            new_ids = {_point_id(item) for item in self._chunk_ids(chunks)}
            stale = [point.id for point in old_points if str(point.id) not in new_ids]
            if stale:
                self.client.delete(
                    collection_name=self.collection_name,
                    points_selector=self._models().PointIdsList(points=stale),
                    wait=True,
                )
            if on_commit is not None:
                on_commit()
            return inserted
        except Exception:
            models = self._models()
            self.client.delete(
                collection_name=self.collection_name,
                points_selector=models.FilterSelector(filter=_filter({"source": {"$in": source_set}})),
                wait=True,
            )
            if old_payloads:
                self.client.upsert(
                    collection_name=self.collection_name,
                    wait=True,
                    points=[
                        models.PointStruct(
                            id=point.id,
                            vector=old_vectors[index],
                            payload=old_payloads[index],
                        )
                        for index, point in enumerate(old_points)
                    ],
                )
            raise

    def update_chunk(self, chunk_id: str, text: str, metadata: Dict[str, Any]) -> bool:
        current = self.get_chunk(chunk_id)
        if current is None:
            return False
        models = self._models()
        vector = self._embed([text])[0]
        body = {
            "chunk_id": chunk_id,
            "text": text,
            "metadata": metadata,
            "acl_tags": str(metadata.get("acl") or "").split(","),
        }
        self.client.upsert(
            collection_name=self.collection_name,
            wait=True,
            points=[models.PointStruct(id=_point_id(chunk_id), vector=vector, payload=body)],
        )
        return True

    def delete_by_ids(self, ids: Sequence[str]) -> int:
        point_ids = [_point_id(item) for item in ids]
        if not point_ids:
            return 0
        self.client.delete(
            collection_name=self.collection_name,
            points_selector=self._models().PointIdsList(points=point_ids),
            wait=True,
        )
        return len(point_ids)

    def delete_by_metadata(self, where: Dict[str, Any]) -> int:
        points = self._scroll(where=where, limit=100000)
        if not points:
            return 0
        self.client.delete(
            collection_name=self.collection_name,
            points_selector=self._models().FilterSelector(filter=_filter(where)),
            wait=True,
        )
        return len(points)

    def update_metadata_for_source(self, source: str, patch: Dict[str, Any]) -> int:
        points = self._scroll(source=source, limit=10000)
        for point in points:
            payload = dict(point.payload or {})
            metadata = {**dict(payload.get("metadata") or {}), **patch}
            self.client.set_payload(
                collection_name=self.collection_name,
                payload={"metadata": metadata, "acl_tags": str(metadata.get("acl") or "").split(",")},
                points=[point.id],
                wait=True,
            )
        return len(points)

    def list_sources(self, limit: int = 10000) -> List[str]:
        sources = {
            str((point.payload or {}).get("metadata", {}).get("source") or "")
            for point in self._scroll(limit=limit)
        }
        return sorted(source for source in sources if source)

    def has_doc_status_metadata(self) -> bool:
        return any(
            "doc_status" in dict((point.payload or {}).get("metadata") or {})
            for point in self._scroll(limit=1000)
        )

    def count(self) -> int:
        return int(self.client.count(collection_name=self.collection_name, exact=True).count)

    def health_check(self, query_probe: bool = True) -> Dict[str, Any]:
        try:
            information = self.client.get_collection(self.collection_name)
            if query_probe and self.count() > 0:
                self._scroll(limit=1)
            return {
                "status": "healthy",
                "backend": "qdrant",
                "points": int(getattr(information, "points_count", 0) or 0),
            }
        except Exception as exc:
            return {"status": "unhealthy", "backend": "qdrant", "error": str(exc)[:500]}

    def drop_collection(self) -> None:
        if self.client.collection_exists(self.collection_name):
            self.client.delete_collection(self.collection_name)

    def reset(self) -> None:
        self.drop_collection()
        self._ensure_collection()

    def close(self) -> None:
        close = getattr(self.client, "close", None)
        if callable(close):
            close()


__all__ = ["QdrantStore"]
