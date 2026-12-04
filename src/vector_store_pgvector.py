"""PostgreSQL + pgvector vector store.

The public surface mirrors :class:`src.vector_store.ChromaStore` closely enough
for the RAG pipeline, document APIs and retrieval tools to use either backend.
PostgreSQL remains the source of truth for chunks and metadata; the BM25 index
is a process-local accelerator rebuilt from those rows when needed.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .utils import get_logger
from .vector_store import BaseVectorStore, Hit, VectorStoreHealthError

logger = get_logger("vector_store_pgvector")

_SAFE_FIELD = re.compile(r"^[A-Za-z0-9_.-]+$")


def _where_to_sql(where: Optional[Dict[str, Any]]) -> tuple[str, List[Any]]:
    """Translate the Chroma-compatible security filter into parameterized SQL."""
    if not where:
        return "", []
    if not isinstance(where, dict):
        raise ValueError(f"非法 where 条件: {where!r}")

    if "$and" in where and len(where) == 1:
        if not isinstance(where.get("$and"), (list, tuple)):
            raise ValueError("$and 需要条件列表")
        parts: List[str] = []
        params: List[Any] = []
        for condition in where.get("$and") or []:
            sql, values = _where_to_sql(condition)
            if sql:
                parts.append(f"({sql})")
                params.extend(values)
        return (" AND ".join(parts), params) if parts else ("", [])
    if "$or" in where and len(where) == 1:
        if not isinstance(where.get("$or"), (list, tuple)):
            raise ValueError("$or 需要条件列表")
        parts = []
        params = []
        for condition in where.get("$or") or []:
            sql, values = _where_to_sql(condition)
            if sql:
                parts.append(f"({sql})")
                params.extend(values)
        # An empty OR cannot match any row. Returning no SQL would silently
        # turn a malformed security filter into "allow all".
        return (" OR ".join(parts), params) if parts else ("FALSE", [])

    parts = []
    params = []
    for key, condition in where.items():
        if key.startswith("$"):
            raise ValueError(f"pgvector 不支持的顶层算子: {key}")
        if not _SAFE_FIELD.match(str(key)):
            raise ValueError(f"pgvector 不支持的 metadata 字段: {key!r}")
        column = f"metadata->>'{key}'"
        if isinstance(condition, dict):
            if len(condition) != 1:
                raise ValueError(f"pgvector 不支持的复合条件: {key}={condition!r}")
            operator, operand = next(iter(condition.items()))
            if operator == "$eq":
                parts.append(f"{column} = %s")
                params.append(str(operand))
            elif operator == "$ne":
                parts.append(f"COALESCE({column}, '') != %s")
                params.append(str(operand))
            elif operator == "$contains_any" and key == "acl":
                if not isinstance(operand, (list, tuple, set)):
                    raise ValueError(f"$contains_any 需要列表: {key}={condition!r}")
                values = list(map(str, operand))
                parts.append(
                    f"(COALESCE({column}, '') = '*' OR "
                    f"string_to_array(COALESCE({column}, ''), ',') && %s)"
                )
                params.append(values)
            elif operator == "$in":
                if not isinstance(operand, (list, tuple, set)):
                    raise ValueError(f"$in 需要列表: {key}={condition!r}")
                values = list(map(str, operand))
                if key == "acl":
                    parts.append(
                        f"(COALESCE({column}, '') = '*' OR "
                        f"string_to_array(COALESCE({column}, ''), ',') && %s)"
                    )
                else:
                    parts.append(f"{column} = ANY(%s)")
                params.append(values)
            elif operator == "$nin":
                if not isinstance(operand, (list, tuple, set)):
                    raise ValueError(f"$nin 需要列表: {key}={condition!r}")
                values = list(map(str, operand))
                if key == "acl":
                    parts.append(
                        f"NOT COALESCE((COALESCE({column}, '') = '*' OR "
                        f"string_to_array(COALESCE({column}, ''), ',') && %s), FALSE)"
                    )
                else:
                    parts.append(f"NOT COALESCE(({column} = ANY(%s)), FALSE)")
                params.append(values)
            else:
                raise ValueError(f"pgvector 不支持的算子 {operator}: {key}")
        else:
            parts.append(f"{column} = %s")
            params.append(str(condition))
    return " AND ".join(parts), params


def _metadata(value: Any) -> Dict[str, Any]:
    try:
        return json.loads(value) if isinstance(value, str) else dict(value or {})
    except Exception:
        return {}


def _restore_table_name(table: str) -> str:
    """Return a PostgreSQL-safe temporary table name (63-byte limit)."""
    return "tmp_restore_" + hashlib.sha256(table.encode("utf-8")).hexdigest()[:24]


def _distance_to_score(distance: float, distance_fn: str) -> float:
    """Convert pgvector's operator value into a similarity score.

    ``<#>`` returns the negative inner product, so sorting ascending is right,
    but the exposed score must flip sign: a raw -42 is a strong match, not a
    value below a default 0 similarity threshold.
    """
    if distance_fn == "l2":
        return 1.0 / (1.0 + max(0.0, float(distance)))
    if distance_fn == "ip":
        return -float(distance)
    return max(0.0, 1.0 - float(distance))


class PgVectorStore(BaseVectorStore):
    """Shared, horizontally scalable vector store for production deployments."""

    def __init__(
        self,
        dsn: str = "",
        collection_name: str = "chinese_rag_kb",
        embedding_model: Any = None,
        distance_fn: str = "cosine",
        hybrid_enabled: bool = False,
        hybrid_fetch_k: int = 20,
        hybrid_bm25_weight: float = 0.5,
        **kwargs: Any,
    ) -> None:
        if not dsn:
            raise VectorStoreHealthError("pgvector 需要配置 pgvector_dsn")
        try:
            import psycopg  # type: ignore
        except Exception as exc:  # noqa: BLE001
            raise VectorStoreHealthError(
                f"未安装 psycopg：{exc}（pip install 'psycopg[binary]' pgvector）"
            ) from exc
        self._psycopg = psycopg
        self.dsn = dsn
        self.collection_name = collection_name
        safe = re.sub(r"[^A-Za-z0-9_]", "_", collection_name)[:40].strip("_") or "kb"
        digest = hashlib.sha256(collection_name.encode("utf-8")).hexdigest()[:8]
        self.table = f"kb_{safe}_{digest}"
        self.embedding_model = embedding_model
        self.distance_fn = str(distance_fn or "cosine").strip().lower()
        if self.distance_fn not in {"cosine", "l2", "ip"}:
            raise ValueError(f"不支持的 pgvector 距离函数: {distance_fn}")
        self.hybrid_enabled = bool(hybrid_enabled)
        self.hybrid_fetch_k = max(1, int(hybrid_fetch_k))
        self.hybrid_bm25_weight = max(0.0, float(hybrid_bm25_weight))
        self._bm25 = None
        self._bm25_revision: Optional[Tuple[int, str]] = None
        self._bm25_lock = threading.RLock()
        self._dim = int(
            kwargs.get("dim")
            or getattr(embedding_model, "dim", 0)
            or getattr(embedding_model, "dimension", 0)
            or 0
        )
        if not self._dim:
            raise VectorStoreHealthError(
                "pgvector 无法从配置或模型元数据确定 embedding 维度；"
                "请配置 embedding.dim / PGVECTOR_DIM，避免构造时额外发起远程探测请求"
            )
        self._init_table()

    @property
    def lexical_signature(self) -> str:
        from src.vector_store import _tokenizer_signature

        return _tokenizer_signature()

    def _connect(self):  # type: ignore[no-untyped-def]
        return self._psycopg.connect(self.dsn, autocommit=True)

    def _init_table(self) -> None:
        opclass = {
            "l2": "vector_l2_ops",
            "ip": "vector_ip_ops",
            "cosine": "vector_cosine_ops",
        }[self.distance_fn]
        index_suffix = {
            "l2": "l2",
            "ip": "ip",
            "cosine": "cosine",
        }[self.distance_fn]
        with self._connect() as conn, conn.cursor() as cursor:
            cursor.execute("CREATE EXTENSION IF NOT EXISTS vector")
            cursor.execute(
                f"CREATE TABLE IF NOT EXISTS {self.table} "
                "(id TEXT PRIMARY KEY, text TEXT NOT NULL, "
                f"embedding vector({self._dim}), metadata JSONB NOT NULL DEFAULT '{{}}', "
                "updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW())"
            )
            cursor.execute(
                f"ALTER TABLE {self.table} ADD COLUMN IF NOT EXISTS "
                "updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()"
            )
            cursor.execute(
                f"CREATE INDEX IF NOT EXISTS {self.table}_source_idx "
                f"ON {self.table} ((metadata->>'source'))"
            )
            if self.distance_fn == "cosine":
                cursor.execute(
                    f"CREATE INDEX IF NOT EXISTS {self.table}_embedding_idx "
                    f"ON {self.table} USING hnsw (embedding {opclass})"
                )
            else:
                # The legacy index was cosine-only. A non-cosine query cannot
                # use it, so create the matching operator-class index and remove
                # the legacy one only when the first non-cosine index is built.
                cursor.execute(
                    f"CREATE INDEX IF NOT EXISTS {self.table}_embedding_{index_suffix}_idx "
                    f"ON {self.table} USING hnsw (embedding {opclass})"
                )
                cursor.execute(f"DROP INDEX IF EXISTS {self.table}_embedding_idx")

    def _invalidate_bm25(self) -> None:
        with self._bm25_lock:
            self._bm25 = None
            self._bm25_revision = None

    def _ensure_bm25(self):
        from src.vector_store import BM25Index

        with self._bm25_lock:
            with self._connect() as conn, conn.cursor() as cursor:
                cursor.execute(
                    f"SELECT COUNT(*), COALESCE(MAX(updated_at)::text, '') "
                    f"FROM {self.table}"
                )
                row = cursor.fetchone() or (0, "")
                revision = (int(row[0] or 0), str(row[1] or ""))
                if self._bm25 is not None and revision == self._bm25_revision:
                    return self._bm25
                if self._bm25 is None:
                    cursor.execute(f"SELECT id, text, metadata FROM {self.table}")
                    rows = cursor.fetchall()
                    self._bm25 = BM25Index(
                        [str(row[0]) for row in rows],
                        [str(row[1] or "") for row in rows],
                        [_metadata(row[2]) for row in rows],
                        tokenizer_signature=self.lexical_signature,
                    )
                else:
                    # Another replica committed after this process built its
                    # index. Rebuild from PostgreSQL rather than serving stale
                    # lexical hits indefinitely.
                    cursor.execute(f"SELECT id, text, metadata FROM {self.table}")
                    rows = cursor.fetchall()
                    self._bm25 = BM25Index(
                        [str(row[0]) for row in rows],
                        [str(row[1] or "") for row in rows],
                        [_metadata(row[2]) for row in rows],
                        tokenizer_signature=self.lexical_signature,
                    )
                self._bm25_revision = revision
            return self._bm25

    def _rows_for_chunks(
        self,
        chunks: Sequence[Any],
        embeddings: Optional[Sequence[Sequence[float]]] = None,
        batch_size: int = 128,
    ) -> List[Tuple[str, str, List[float], str]]:
        items = list(chunks or [])
        if not items:
            return []
        if embeddings is None:
            if self.embedding_model is None:
                raise RuntimeError("未提供 embeddings 且未配置 embedding 模型")
            texts = [str(getattr(chunk, "text", "") or "") for chunk in items]
            vectors = self.embedding_model.encode(texts, batch_size=batch_size).tolist()
        else:
            vectors = [list(map(float, vector)) for vector in embeddings]
        rows = []
        for chunk, vector in zip(items, vectors):
            metadata = dict(getattr(chunk, "metadata", None) or {})
            source = str(metadata.get("source") or metadata.get("filepath") or "unknown")
            page = int(metadata.get("page") or 1)
            chunk_id = str(
                getattr(chunk, "chunk_id", "")
                or metadata.get("id")
                or hashlib.md5(
                    f"{source}|{page}|{getattr(chunk, 'index', 0)}".encode("utf-8")
                ).hexdigest()
            )
            if len(vector) != self._dim:
                raise ValueError(
                    f"embedding 维度不一致：期望 {self._dim}，实际 {len(vector)}"
                )
            rows.append(
                (
                    chunk_id,
                    str(getattr(chunk, "text", "") or ""),
                    vector,
                    json.dumps(metadata, ensure_ascii=False),
                )
            )
        return rows

    @staticmethod
    def _insert_rows(cursor, table: str, rows: Sequence[Tuple[Any, ...]]) -> None:
        if not rows:
            return
        cursor.executemany(
            f"INSERT INTO {table} (id, text, embedding, metadata) "
            "VALUES (%s,%s,%s::vector,%s::jsonb) "
            "ON CONFLICT (id) DO UPDATE SET text=EXCLUDED.text, "
            "embedding=EXCLUDED.embedding, metadata=EXCLUDED.metadata, "
            "updated_at=NOW()",
            rows,
        )

    def add_chunks(
        self,
        chunks: Sequence[Any],
        embeddings: Optional[Sequence[Sequence[float]]] = None,
        batch_size: int = 128,
    ) -> int:
        rows = self._rows_for_chunks(chunks, embeddings, batch_size)
        if not rows:
            return 0
        with self._connect() as conn, conn.cursor() as cursor:
            self._insert_rows(cursor, self.table, rows)
        self._invalidate_bm25()
        return len(rows)

    def replace_chunks_for_sources(
        self,
        chunks: Sequence[Any],
        sources: Sequence[str],
        on_commit: Optional[Any] = None,
    ) -> int:
        source_list = sorted({str(source) for source in sources if source})
        if not source_list:
            raise ValueError("replace_chunks_for_sources 需要至少一个 source")
        rows = self._rows_for_chunks(chunks)
        if not rows:
            if on_commit is not None:
                on_commit()
            return 0
        where_sql, where_params = _where_to_sql({"source": {"$in": source_list}})
        # PostgreSQL truncates identifiers at 63 bytes. Use a fixed-length
        # digest so the compensation table cannot collide after truncation.
        restore_table = _restore_table_name(self.table)
        conn = self._psycopg.connect(self.dsn, autocommit=False)
        try:
            with conn.cursor() as cursor:
                # Snapshot old rows before publishing the replacement. New
                # vectors commit first; the DB-side callback then runs. If the
                # callback fails, the old rows are restored on the same
                # connection so the ledger and retrieval data agree.
                cursor.execute(f"DROP TABLE IF EXISTS {restore_table}")
                cursor.execute(
                    f"CREATE TEMP TABLE {restore_table} AS "
                    f"SELECT id, text, embedding, metadata FROM {self.table} "
                    f"WHERE {where_sql}",
                    tuple(where_params),
                )
                cursor.execute(
                    f"DELETE FROM {self.table} WHERE {where_sql}", tuple(where_params)
                )
                self._insert_rows(cursor, self.table, rows)
            conn.commit()
            if on_commit is not None:
                try:
                    on_commit()
                except Exception as callback_exc:
                    try:
                        with conn.cursor() as cursor:
                            cursor.execute(
                                f"DELETE FROM {self.table} WHERE {where_sql}",
                                tuple(where_params),
                            )
                            cursor.execute(
                                f"INSERT INTO {self.table} "
                                "(id, text, embedding, metadata) "
                                f"SELECT id, text, embedding, metadata FROM {restore_table}"
                            )
                        conn.commit()
                    except Exception as restore_exc:
                        conn.rollback()
                        raise RuntimeError(
                            "pgvector 写入后的数据库回调失败，且旧向量恢复失败；"
                            f"sources={source_list}, callback_error={callback_exc}, "
                            f"restore_error={restore_exc}"
                        ) from callback_exc
                    self._invalidate_bm25()
                    raise
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        self._invalidate_bm25()
        return len(rows)

    def _vector_hits(
        self,
        cursor,
        vector: Sequence[float],
        top_k: int,
        where: Optional[Dict[str, Any]],
        score_threshold: float,
    ) -> List[Hit]:
        where_sql, where_params = _where_to_sql(where)
        operator = {"l2": "<->", "ip": "<#>", "cosine": "<=>"}.get(
            str(self.distance_fn).lower(), "<=>"
        )
        sql = (
            f"SELECT id, text, metadata, embedding {operator} %s::vector AS distance "
            f"FROM {self.table}"
        )
        params: List[Any] = [list(map(float, vector))]
        if where_sql:
            sql += f" WHERE {where_sql}"
            params.extend(where_params)
        sql += f" ORDER BY distance ASC LIMIT {max(1, int(top_k))}"
        cursor.execute(sql, params)
        hits: List[Hit] = []
        for row in cursor.fetchall():
            distance = float(row[3] or 0.0)
            score = _distance_to_score(distance, self.distance_fn)
            if score < float(score_threshold or 0.0):
                continue
            hits.append(
                Hit(
                    id=str(row[0]),
                    text=str(row[1] or ""),
                    score=score,
                    metadata=_metadata(row[2]),
                )
            )
        return hits

    def _fuse(
        self,
        vector_hits: List[Hit],
        keyword_query: str,
        top_k: int,
        where: Optional[Dict[str, Any]],
    ) -> List[Hit]:
        if not self.hybrid_enabled:
            return vector_hits
        rrf: Dict[str, float] = {}
        by_id: Dict[str, Hit] = {}
        for rank, hit in enumerate(vector_hits):
            rrf[hit.id] = rrf.get(hit.id, 0.0) + 1.0 / (60 + rank + 1)
            by_id[hit.id] = hit
        bm25 = self._ensure_bm25()
        for rank, (chunk_id, score) in enumerate(
            bm25.search(keyword_query, top_k=self.hybrid_fetch_k, where=where)
        ):
            rrf[chunk_id] = rrf.get(chunk_id, 0.0) + self.hybrid_bm25_weight / (
                60 + rank + 1
            )
            if chunk_id not in by_id:
                item = bm25.get_by_id(chunk_id)
                if item is not None:
                    text, metadata = item
                    by_id[chunk_id] = Hit(
                        id=chunk_id,
                        text=text,
                        score=score / (1.0 + score),
                        metadata={
                            **dict(metadata or {}),
                            "_score_kind": "keyword",
                        },
                    )
        if not rrf:
            return []
        result: List[Hit] = []
        for chunk_id in sorted(rrf, key=lambda value: -rrf[value])[: max(1, int(top_k))]:
            hit = by_id[chunk_id]
            metadata = dict(hit.metadata or {})
            metadata["_fusion_score"] = float(rrf[chunk_id])
            metadata.setdefault("_score_kind", "fusion")
            result.append(
                Hit(
                    id=hit.id,
                    text=hit.text,
                    score=float(rrf[chunk_id]),
                    metadata=metadata,
                )
            )
        return result

    def query_batch(
        self,
        query_texts: List[str],
        top_k: int = 5,
        where: Optional[Dict[str, Any]] = None,
        score_threshold: float = 0.0,
        keyword_queries: Optional[List[str]] = None,
    ) -> List[List[Hit]]:
        if not query_texts:
            return []
        if keyword_queries is not None and len(keyword_queries) != len(query_texts):
            raise ValueError("keyword_queries 与 query_texts 数量必须一致")
        if self.embedding_model is None:
            raise RuntimeError("当前未配置 embedding 模型，无法进行语义检索")
        vectors = self.embedding_model.encode(
            query_texts, batch_size=len(query_texts)
        ).tolist()
        results: List[List[Hit]] = []
        with self._connect() as conn, conn.cursor() as cursor:
            for index, vector in enumerate(vectors):
                fetch_k = (
                    max(int(top_k), int(self.hybrid_fetch_k))
                    if self.hybrid_enabled
                    else int(top_k)
                )
                hits = self._vector_hits(cursor, vector, fetch_k, where, score_threshold)
                lexical = (
                    keyword_queries[index]
                    if keyword_queries is not None
                    else query_texts[index]
                )
                results.append(self._fuse(hits, lexical, top_k, where))
        return results

    def query(
        self,
        query_text: str,
        top_k: int = 5,
        where: Optional[Dict[str, Any]] = None,
        score_threshold: float = 0.0,
        keyword_query: Optional[str] = None,
    ) -> List[Hit]:
        result = self.query_batch(
            [query_text],
            top_k=top_k,
            where=where,
            score_threshold=score_threshold,
            keyword_queries=[
                keyword_query if keyword_query is not None else query_text
            ],
        )
        return result[0] if result else []

    def get_by_sources(
        self,
        sources: Sequence[str],
        where: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, List[Hit]]:
        return self._get_sources(sources, where)

    def get_by_source(
        self, source: str, where: Optional[Dict[str, Any]] = None
    ) -> List[Hit]:
        return self._get_sources([source], where).get(str(source), [])

    def _get_sources(
        self,
        sources: Sequence[str],
        where: Optional[Dict[str, Any]],
    ) -> Dict[str, List[Hit]]:
        source_list = [str(source) for source in sources if source]
        if not source_list:
            return {}
        conditions = [{"source": {"$in": source_list}}]
        if where:
            conditions.append(where)
        combined = conditions[0] if len(conditions) == 1 else {"$and": conditions}
        sql, params = _where_to_sql(combined)
        with self._connect() as conn, conn.cursor() as cursor:
            cursor.execute(
                f"SELECT id, text, metadata FROM {self.table} WHERE {sql}",
                tuple(params),
            )
            grouped: Dict[str, List[Hit]] = {}
            for chunk_id, text, raw_meta in cursor.fetchall():
                metadata = _metadata(raw_meta)
                source = str(metadata.get("source") or "")
                grouped.setdefault(source, []).append(
                    Hit(str(chunk_id), str(text or ""), 1.0, metadata)
                )
        for hits in grouped.values():
            if all(h.metadata.get("chunk_index") is not None for h in hits):
                hits.sort(key=lambda hit: int(hit.metadata.get("chunk_index") or 0))
        return grouped

    def get_source_chunks(
        self,
        source: str,
        *,
        where: Optional[Dict[str, Any]] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> List[Hit]:
        conditions = [{"source": source}]
        if where:
            conditions.append(where)
        combined = conditions[0] if len(conditions) == 1 else {"$and": conditions}
        sql, params = _where_to_sql(combined)
        params.extend([max(1, int(limit)), max(0, int(offset))])
        with self._connect() as conn, conn.cursor() as cursor:
            cursor.execute(
                f"SELECT id, text, metadata FROM {self.table} WHERE {sql} "
                "ORDER BY COALESCE((metadata->>'chunk_index')::int, 2147483647), id "
                "LIMIT %s OFFSET %s",
                tuple(params),
            )
            return [
                Hit(str(row[0]), str(row[1] or ""), 1.0, _metadata(row[2]))
                for row in cursor.fetchall()
            ]

    def get_chunk(
        self,
        chunk_id: str,
        where: Optional[Dict[str, Any]] = None,
    ) -> Optional[Hit]:
        sql, params = _where_to_sql(where)
        query = f"SELECT id, text, metadata FROM {self.table} WHERE id = %s"
        values: List[Any] = [chunk_id]
        if sql:
            query += f" AND ({sql})"
            values.extend(params)
        with self._connect() as conn, conn.cursor() as cursor:
            cursor.execute(query, tuple(values))
            row = cursor.fetchone()
        if row is None:
            return None
        return Hit(str(row[0]), str(row[1] or ""), 1.0, _metadata(row[2]))

    def update_chunk(
        self,
        chunk_id: str,
        text: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> bool:
        if self.embedding_model is None:
            raise RuntimeError("当前未配置 embedding 模型，无法更新分块")
        vector = self.embedding_model.encode([text], batch_size=1).tolist()[0]
        current = self.get_chunk(chunk_id)
        if current is None:
            return False
        merged = {**dict(current.metadata or {}), **dict(metadata or {})}
        with self._connect() as conn, conn.cursor() as cursor:
            cursor.execute(
                f"UPDATE {self.table} SET text=%s, embedding=%s::vector, "
                "metadata=%s::jsonb, updated_at=NOW() WHERE id=%s",
                (text, vector, json.dumps(merged, ensure_ascii=False), chunk_id),
            )
        self._invalidate_bm25()
        return True

    def delete_by_ids(self, ids: Sequence[str]) -> int:
        values = list(ids or [])
        if not values:
            return 0
        with self._connect() as conn, conn.cursor() as cursor:
            cursor.execute(f"DELETE FROM {self.table} WHERE id = ANY(%s)", (values,))
            count = int(cursor.rowcount or 0)
        self._invalidate_bm25()
        return count

    def delete_by_metadata(self, where: Dict[str, Any]) -> int:
        if not where:
            raise ValueError("where 条件不能为空，避免误删")
        sql, params = _where_to_sql(where)
        if not sql:
            raise ValueError("where 条件不能为空，避免误删")
        with self._connect() as conn, conn.cursor() as cursor:
            cursor.execute(f"DELETE FROM {self.table} WHERE {sql}", tuple(params))
            count = int(cursor.rowcount or 0)
        self._invalidate_bm25()
        return count

    def update_metadata_for_source(self, source: str, patch: Dict[str, Any]) -> int:
        if not source or not patch:
            raise ValueError("source 与 patch 不能为空")
        with self._connect() as conn, conn.cursor() as cursor:
            cursor.execute(
                f"UPDATE {self.table} SET metadata = metadata || %s::jsonb "
                ", updated_at=NOW() WHERE metadata->>'source' = %s",
                (json.dumps(patch, ensure_ascii=False), source),
            )
            count = int(cursor.rowcount or 0)
        self._invalidate_bm25()
        return count

    def list_sources(
        self, where: Optional[Dict[str, Any]] = None
    ) -> List[Dict[str, Any]]:
        sql, params = _where_to_sql(where)
        query = (
            "SELECT COALESCE(metadata->>'source', metadata->>'filepath', 'unknown') "
            f"AS source, COUNT(*) AS chunks FROM {self.table}"
        )
        if sql:
            query += f" WHERE {sql}"
        query += " GROUP BY source ORDER BY chunks DESC"
        with self._connect() as conn, conn.cursor() as cursor:
            cursor.execute(query, tuple(params))
            return [
                {"source": str(row[0]), "chunks": int(row[1])}
                for row in cursor.fetchall()
            ]

    def has_doc_status_metadata(self) -> bool:
        with self._connect() as conn, conn.cursor() as cursor:
            cursor.execute(
                f"SELECT 1 FROM {self.table} "
                "WHERE metadata->>'doc_status' = ANY(%s) LIMIT 1",
                (["active", "draft", "expired"],),
            )
            return cursor.fetchone() is not None

    def count(self) -> int:
        with self._connect() as conn, conn.cursor() as cursor:
            cursor.execute(f"SELECT COUNT(*) FROM {self.table}")
            row = cursor.fetchone()
            return int(row[0] if row else 0)

    def health_check(self, query_probe: bool = True) -> Dict[str, Any]:
        try:
            total = self.count()
            if query_probe and total:
                with self._connect() as conn, conn.cursor() as cursor:
                    cursor.execute(f"SELECT id, text, metadata FROM {self.table} LIMIT 1")
                    cursor.fetchone()
            return {
                "status": "healthy",
                "backend": "pgvector",
                "active_collection": self.collection_name,
                "collections": [
                    {"name": self.collection_name, "count": total}
                ],
            }
        except Exception as exc:  # noqa: BLE001
            raise VectorStoreHealthError(f"pgvector 健康检查失败: {exc}") from exc

    def drop_collection(self) -> None:
        with self._connect() as conn, conn.cursor() as cursor:
            cursor.execute(f"DROP TABLE IF EXISTS {self.table}")
        self._invalidate_bm25()

    def reset(self) -> None:
        self.drop_collection()
        self._init_table()

    def close(self) -> None:
        self._invalidate_bm25()


__all__ = [
    "PgVectorStore",
    "_distance_to_score",
    "_restore_table_name",
    "_where_to_sql",
]
