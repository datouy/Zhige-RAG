"""PostgreSQL/pgvector storage for chunks, vectors and lexical retrieval.

The production backend keeps chunks, embeddings, metadata and the Chinese
lexical index in one relational table. Mutations can run inside the caller's
SQLAlchemy Session and commit atomically with document records, versions,
assets, KB statistics and original-document blobs.

PostgreSQL uses ``vector``, a generated ``tsvector`` over pre-tokenized text,
and JSONB metadata. An opt-in SQLite compatibility mode exists only for tests
and single-process development; it is never reported as shared or HA storage.
"""
from __future__ import annotations

import json
import math
import re
from collections import OrderedDict
from contextlib import contextmanager
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from .utils import get_logger
from .vector_store import (
    BaseVectorStore,
    Hit,
    VectorStoreHealthError,
    _chunk_storage_id,
    _metadata_matches,
    _tokenize,
    _tokenizer_signature,
)

logger = get_logger("vector_store_pgvector")

_SAFE_TOKEN_RE = re.compile(r"[^0-9A-Za-z_\u4e00-\u9fff]+")
_PG_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def _normalize_dsn(dsn: str) -> str:
    value = str(dsn or "").strip()
    if value.startswith("postgres://"):
        value = "postgresql://" + value[len("postgres://") :]
    if value.startswith(("postgresql://", "postgres://")):
        value = "postgresql+psycopg://" + value.split("://", 1)[1]
    return value


def _json_dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str, separators=(",", ":"))


def _json_load(value: Any, default: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if value is None:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError, json.JSONDecodeError):
        return default


def _vector_literal(vector: Sequence[float]) -> str:
    values: List[str] = []
    for raw in vector:
        value = float(raw)
        if not math.isfinite(value):
            raise ValueError("向量包含 NaN 或无穷值")
        values.append(format(value, ".9g"))
    return "[" + ",".join(values) + "]"


def _safe_metadata(metadata: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key, value in (metadata or {}).items():
        if isinstance(value, (str, int, float, bool)) or value is None:
            out[str(key)] = value
        else:
            out[str(key)] = str(value)
    return out


def tokenize_lexical(value: str) -> List[str]:
    """Turn mixed Chinese/identifier text into safe PostgreSQL lexemes."""
    tokens: List[str] = []
    seen: set[str] = set()
    for raw in _tokenize(str(value or "")):
        token = _SAFE_TOKEN_RE.sub("", raw).lower()
        if not token or token in seen:
            continue
        seen.add(token)
        tokens.append(token[:128])
    return tokens


def _lexical_document(value: str) -> str:
    return " ".join(tokenize_lexical(value))


def _lexical_query(value: str) -> str:
    return " | ".join(tokenize_lexical(value)[:64])


def _advisory_lock_key(collection_name: str, source: str) -> str:
    """Build an unambiguous PostgreSQL-safe key for a collection/source pair.

    PostgreSQL text parameters reject NUL bytes, so a ``\x00`` separator fails
    before the advisory lock can even be acquired.  Length-prefixing keeps the
    encoding collision-free without relying on a control character.
    """
    collection = str(collection_name)
    return f"{len(collection)}:{collection}{source}"


def _bind_numbered_where(where: Optional[Dict[str, Any]]) -> tuple[str, Dict[str, Any]]:
    """Compile filters and replace positional placeholders with named binds."""
    sql, values = _where_to_sql(where)
    params: Dict[str, Any] = {}
    for index, value in enumerate(values):
        params[f"m{index}"] = value
    for index in reversed(range(len(values))):
        prefix, _marker, suffix = sql.rpartition("%s")
        sql = prefix + f":m{index}" + suffix
    return sql, params


def _where_to_sql(where: Optional[Dict[str, Any]]) -> tuple[str, List[Any]]:
    """Compile Chroma-style filters with metadata keys passed as bind values."""
    if not where:
        return "", []
    if not isinstance(where, dict):
        raise ValueError(f"非法 where 条件: {where!r}")

    parts: List[str] = []
    params: List[Any] = []
    for key, cond in where.items():
        if key == "$and":
            children = cond if isinstance(cond, (list, tuple)) else []
            child_parts: List[str] = []
            for child in children:
                sql, child_params = _where_to_sql(child)
                if sql:
                    child_parts.append(f"({sql})")
                    params.extend(child_params)
            if child_parts:
                parts.append("(" + " AND ".join(child_parts) + ")")
            continue
        if key == "$or":
            children = cond if isinstance(cond, (list, tuple)) else []
            child_parts = []
            for child in children:
                sql, child_params = _where_to_sql(child)
                if sql:
                    child_parts.append(f"({sql})")
                    params.extend(child_params)
            if child_parts:
                parts.append("(" + " OR ".join(child_parts) + ")")
            continue
        if str(key).startswith("$"):
            raise ValueError(f"pgvector 不支持的顶层算子: {key}")
        field_key = str(key)
        if not field_key or "\x00" in field_key or len(field_key) > 128:
            raise ValueError("metadata 字段名不合法")

        field = "jsonb_extract_path_text(metadata, %s)"
        if isinstance(cond, dict):
            if len(cond) != 1:
                raise ValueError(f"pgvector 不支持的复合条件: {key}={cond!r}")
            op, operand = next(iter(cond.items()))
            if op == "$eq":
                parts.append(f"{field} = %s")
                params.extend([field_key, str(operand)])
            elif op == "$ne":
                parts.append(f"COALESCE({field}, '') != %s")
                params.extend([field_key, str(operand)])
            elif op == "$in":
                if not isinstance(operand, (list, tuple, set)):
                    raise ValueError(f"$in 需要列表: {key}={cond!r}")
                parts.append(f"{field} = ANY(%s)")
                params.extend([field_key, list(map(str, operand))])
            elif op == "$nin":
                if not isinstance(operand, (list, tuple, set)):
                    raise ValueError(f"$nin 需要列表: {key}={cond!r}")
                parts.append(f"({field} IS NULL OR NOT ({field} = ANY(%s)))")
                params.extend([field_key, field_key, list(map(str, operand))])
            else:
                raise ValueError(f"pgvector 不支持的算子 {op}: {key}")
        else:
            parts.append(f"{field} = %s")
            params.extend([field_key, str(cond)])
    return " AND ".join(parts), params


class PgVectorStore(BaseVectorStore):
    """Unified PostgreSQL vector and lexical store."""

    backend_name = "pgvector"

    def __init__(
        self,
        dsn: str = "",
        collection_name: str = "chinese_rag_kb",
        embedding_model: Any = None,
        distance_fn: str = "cosine",
        hybrid_enabled: bool = False,
        hybrid_fetch_k: int = 20,
        hybrid_bm25_weight: float = 0.5,
        *,
        engine: Optional[Engine] = None,
        session_factory: Any = None,
        allow_sqlite_compat: bool = False,
        **_: Any,
    ) -> None:
        if engine is None:
            if not dsn:
                raise VectorStoreHealthError("pgvector 需要 DATABASE_URL 或 pgvector_dsn")
            try:
                engine = create_engine(
                    _normalize_dsn(dsn), pool_pre_ping=True, pool_recycle=1800
                )
            except Exception as exc:  # noqa: BLE001
                raise VectorStoreHealthError(f"无法创建 PostgreSQL 引擎: {exc}") from exc

        self.engine = engine
        self.dialect_name = str(engine.dialect.name or "").lower()
        self.is_postgres = self.dialect_name == "postgresql"
        if not self.is_postgres and not allow_sqlite_compat:
            raise VectorStoreHealthError(
                "pgvector 后端必须连接 PostgreSQL；SQLite 兼容模式仅允许测试显式启用"
            )
        if not self.is_postgres and self.dialect_name != "sqlite":
            raise VectorStoreHealthError(f"不支持的统一向量存储方言: {self.dialect_name}")

        self._session_factory = session_factory or sessionmaker(
            bind=engine, autoflush=False, autocommit=False
        )
        self.dsn = dsn
        self.collection_name = str(collection_name)
        self.embedding_model = embedding_model
        self.distance_fn = str(distance_fn or "cosine").lower()
        self.hybrid_enabled = bool(hybrid_enabled)
        self.hybrid_fetch_k = max(1, int(hybrid_fetch_k or 20))
        self.hybrid_bm25_weight = max(0.0, float(hybrid_bm25_weight or 0.0))
        self._dim: Optional[int] = getattr(embedding_model, "dim", None) or None
        self.transaction_mode = "postgres_acid" if self.is_postgres else "sql_acid"
        self.acid_capable = True
        self.shared_storage = self.is_postgres
        self._indexed_dimensions: set[int] = set()
        self._pending_dimensions: set[int] = set()
        self._init_schema()

    @property
    def session_factory(self) -> Any:
        return self._session_factory

    @property
    def lexical_signature(self) -> str:
        return _tokenizer_signature()

    @contextmanager
    def _write_session(self, session: Optional[Session]) -> Iterator[Session]:
        if session is not None:
            yield session
            return
        db = self._session_factory()
        try:
            with db.begin():
                yield db
        finally:
            db.close()

    @contextmanager
    def _read_session(self) -> Iterator[Session]:
        db = self._session_factory()
        try:
            yield db
        finally:
            db.close()

    def _init_schema(self) -> None:
        if self.is_postgres:
            try:
                with self.engine.begin() as conn:
                    conn.execute(text("SELECT pg_advisory_xact_lock(1416127847)"))
                    installed = conn.execute(
                        text(
                            "SELECT extversion FROM pg_extension "
                            "WHERE extname = 'vector'"
                        )
                    ).scalar()
                    if not installed:
                        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
                    conn.execute(
                        text(
                            """
                            CREATE TABLE IF NOT EXISTS rag_chunks (
                                collection_name VARCHAR(255) NOT NULL,
                                id VARCHAR(128) NOT NULL,
                                source VARCHAR(1024) NOT NULL,
                                chunk_index INTEGER NOT NULL DEFAULT 0,
                                text TEXT NOT NULL,
                                metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
                                embedding vector,
                                embedding_dim INTEGER,
                                lexical_text TEXT NOT NULL DEFAULT '',
                                lexical_tsv tsvector GENERATED ALWAYS AS
                                    (to_tsvector('simple', lexical_text)) STORED,
                                updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                                PRIMARY KEY (collection_name, id)
                            )
                            """
                        )
                    )
                    conn.execute(
                        text(
                            "CREATE INDEX IF NOT EXISTS ix_rag_chunks_collection_source "
                            "ON rag_chunks (collection_name, source)"
                        )
                    )
                    conn.execute(
                        text(
                            "CREATE INDEX IF NOT EXISTS ix_rag_chunks_lexical_tsv "
                            "ON rag_chunks USING gin (lexical_tsv)"
                        )
                    )
                    conn.execute(
                        text(
                            """
                            CREATE TABLE IF NOT EXISTS rag_collection_revisions (
                                collection_name VARCHAR(255) PRIMARY KEY,
                                revision BIGINT NOT NULL DEFAULT 0,
                                updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                            )
                            """
                        )
                    )
            except Exception as exc:  # noqa: BLE001
                raise VectorStoreHealthError(
                    "无法初始化 PostgreSQL/pgvector 表；请确认 vector 扩展已安装且账号有建表权限: "
                    f"{exc}"
                ) from exc
            return

        with self.engine.begin() as conn:
            conn.execute(
                text(
                    """
                    CREATE TABLE IF NOT EXISTS rag_chunks (
                        collection_name TEXT NOT NULL,
                        id TEXT NOT NULL,
                        source TEXT NOT NULL,
                        chunk_index INTEGER NOT NULL DEFAULT 0,
                        text TEXT NOT NULL,
                        metadata TEXT NOT NULL DEFAULT '{}',
                        embedding_json TEXT NOT NULL DEFAULT '[]',
                        embedding_dim INTEGER,
                        lexical_text TEXT NOT NULL DEFAULT '',
                        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        PRIMARY KEY (collection_name, id)
                    )
                    """
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_rag_chunks_collection_source "
                    "ON rag_chunks (collection_name, source)"
                )
            )
            conn.execute(
                text(
                    """
                    CREATE TABLE IF NOT EXISTS rag_collection_revisions (
                        collection_name TEXT PRIMARY KEY,
                        revision INTEGER NOT NULL DEFAULT 0,
                        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )
                    """
                )
            )

    def _bump_revision(self, session: Session) -> int:
        if self.is_postgres:
            session.execute(
                text(
                    "INSERT INTO rag_collection_revisions (collection_name, revision) "
                    "VALUES (:c, 0) ON CONFLICT (collection_name) DO NOTHING"
                ),
                {"c": self.collection_name},
            )
            row = session.execute(
                text(
                    "UPDATE rag_collection_revisions SET revision = revision + 1, "
                    "updated_at = now() WHERE collection_name = :c RETURNING revision"
                ),
                {"c": self.collection_name},
            ).first()
        else:
            session.execute(
                text(
                    "INSERT INTO rag_collection_revisions (collection_name, revision) "
                    "VALUES (:c, 0) ON CONFLICT(collection_name) DO NOTHING"
                ),
                {"c": self.collection_name},
            )
            session.execute(
                text(
                    "UPDATE rag_collection_revisions SET revision = revision + 1, "
                    "updated_at = CURRENT_TIMESTAMP WHERE collection_name = :c"
                ),
                {"c": self.collection_name},
            )
            row = session.execute(
                text(
                    "SELECT revision FROM rag_collection_revisions WHERE collection_name = :c"
                ),
                {"c": self.collection_name},
            ).first()
        return int(row[0] if row else 0)

    @property
    def content_revision(self) -> str:
        with self._read_session() as db:
            row = db.execute(
                text(
                    "SELECT revision FROM rag_collection_revisions WHERE collection_name = :c"
                ),
                {"c": self.collection_name},
            ).first()
        return f"{self.collection_name}:{int(row[0] if row else 0)}"

    def _advisory_lock_sources(self, session: Session, sources: Sequence[str]) -> None:
        if not self.is_postgres:
            return
        for source in sorted(set(sources)):
            session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": _advisory_lock_key(self.collection_name, source)},
            )

    def lock_sources(self, session: Session, sources: Sequence[str]) -> None:
        """Serialize concurrent writers for the given sources (transaction scoped)."""
        self._advisory_lock_sources(session, sources)

    def _ensure_dimension_index(self, dimension: int) -> None:
        if not self.is_postgres:
            return
        if dimension <= 0 or dimension > 2000:
            self._pending_dimensions.discard(dimension)
            return
        if dimension in self._indexed_dimensions:
            self._pending_dimensions.discard(dimension)
            return
        ops = {"l2": "vector_l2_ops", "ip": "vector_ip_ops"}.get(
            self.distance_fn, "vector_cosine_ops"
        )
        index_name = f"ix_rag_chunks_hnsw_{dimension}_{self.distance_fn}"
        if not _PG_IDENT_RE.fullmatch(index_name):
            return
        try:
            with self.engine.begin() as conn:
                conn.execute(
                    text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                    {"key": index_name},
                )
                conn.execute(
                    text(
                        f"CREATE INDEX IF NOT EXISTS {index_name} ON rag_chunks "
                        f"USING hnsw ((embedding::vector({int(dimension)})) {ops}) "
                        f"WHERE embedding_dim = {int(dimension)}"
                    )
                )
        except Exception as exc:  # noqa: BLE001 - exact scan remains correct
            logger.warning("创建 pgvector HNSW 索引失败，继续使用精确检索: %s", exc)
        finally:
            self._indexed_dimensions.add(dimension)
            self._pending_dimensions.discard(dimension)

    def _schedule_dimension_index(
        self, dimension: int, *, external_session: bool
    ) -> None:
        """Create HNSW outside write transactions; defer external session writes.

        Running CREATE INDEX on another connection while the caller still owns
        an uncommitted row lock can deadlock on PostgreSQL.  A write through an
        external session therefore only records the dimension; the next read
        path creates the index before opening its own read transaction.
        """
        if not self.is_postgres:
            return
        if external_session:
            self._pending_dimensions.add(int(dimension))
            return
        self._ensure_dimension_index(int(dimension))

    def _ensure_dimensions_indexed(self, dimensions: Iterable[int]) -> None:
        if not self.is_postgres:
            return
        for dimension in sorted({int(value) for value in dimensions if int(value) > 0}):
            self._ensure_dimension_index(dimension)

    def _chunk_rows(
        self,
        chunks: Sequence[Any],
        embeddings: Optional[Sequence[Sequence[float]]],
        batch_size: int,
    ) -> List[Dict[str, Any]]:
        raw_chunks = list(chunks or [])
        if not raw_chunks:
            return []
        unique: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        for position, chunk in enumerate(raw_chunks):
            metadata = _safe_metadata(getattr(chunk, "metadata", None))
            source = str(metadata.get("source") or metadata.get("filepath") or "unknown")
            page = int(metadata.get("page") or 1)
            chunk_index = int(getattr(chunk, "index", 0) or 0)
            metadata.setdefault("chunk_index", chunk_index)
            chunk_id = _chunk_storage_id(source, page, chunk_index, metadata)
            unique[chunk_id] = {
                "id": chunk_id,
                "source": source,
                "chunk_index": chunk_index,
                "text": str(getattr(chunk, "text", "") or ""),
                "metadata": metadata,
                "position": position,
            }

        if embeddings is not None:
            provided = list(embeddings)
            if len(provided) != len(raw_chunks):
                raise ValueError("embeddings 与 chunks 数量必须一致")
            for item in unique.values():
                vector = [float(v) for v in provided[item["position"]]]
                if not vector:
                    raise ValueError("embedding 不能为空")
                item["embedding"] = vector
        else:
            if self.embedding_model is None:
                raise RuntimeError("未提供 embeddings 且未配置 embedding 模型")
            texts = [item["text"] for item in unique.values()]
            vectors: List[Sequence[float]] = []
            step = max(1, int(batch_size or 128))
            for start in range(0, len(texts), step):
                encoded = self.embedding_model.encode(
                    texts[start : start + step], batch_size=step
                )
                vectors.extend(encoded.tolist() if hasattr(encoded, "tolist") else encoded)
            for item, vector in zip(unique.values(), vectors):
                item["embedding"] = [float(v) for v in vector]

        rows: List[Dict[str, Any]] = []
        for item in unique.values():
            vector = item["embedding"]
            if self._dim is None:
                self._dim = len(vector)
            elif len(vector) != int(self._dim):
                raise ValueError(f"向量维度不一致：期望 {self._dim}，实际 {len(vector)}")
            rows.append(
                {
                    "collection": self.collection_name,
                    "id": item["id"],
                    "source": item["source"],
                    "chunk_index": item["chunk_index"],
                    "text": item["text"],
                    "metadata": _json_dump(item["metadata"]),
                    "embedding": _vector_literal(vector),
                    "embedding_dim": len(vector),
                    "lexical": _lexical_document(item["text"]),
                }
            )
        return rows

    def _insert_rows(self, session: Session, rows: Sequence[Dict[str, Any]]) -> int:
        if not rows:
            return 0
        if self.is_postgres:
            session.execute(
                text(
                    """
                    INSERT INTO rag_chunks
                        (collection_name, id, source, chunk_index, text, metadata,
                         embedding, embedding_dim, lexical_text, updated_at)
                    VALUES
                        (:collection, :id, :source, :chunk_index, :text,
                         CAST(:metadata AS jsonb), CAST(:embedding AS vector),
                         :embedding_dim, :lexical, now())
                    ON CONFLICT (collection_name, id) DO UPDATE SET
                        source = EXCLUDED.source,
                        chunk_index = EXCLUDED.chunk_index,
                        text = EXCLUDED.text,
                        metadata = EXCLUDED.metadata,
                        embedding = EXCLUDED.embedding,
                        embedding_dim = EXCLUDED.embedding_dim,
                        lexical_text = EXCLUDED.lexical_text,
                        updated_at = now()
                    """
                ),
                list(rows),
            )
        else:
            session.execute(
                text(
                    """
                    INSERT INTO rag_chunks
                        (collection_name, id, source, chunk_index, text, metadata,
                         embedding_json, embedding_dim, lexical_text)
                    VALUES
                        (:collection, :id, :source, :chunk_index, :text, :metadata,
                         :embedding, :embedding_dim, :lexical)
                    ON CONFLICT(collection_name, id) DO UPDATE SET
                        source = excluded.source,
                        chunk_index = excluded.chunk_index,
                        text = excluded.text,
                        metadata = excluded.metadata,
                        embedding_json = excluded.embedding_json,
                        embedding_dim = excluded.embedding_dim,
                        lexical_text = excluded.lexical_text,
                        updated_at = CURRENT_TIMESTAMP
                    """
                ),
                list(rows),
            )
        return len(rows)

    def add_chunks(
        self,
        chunks: Sequence[Any],
        embeddings: Optional[Sequence[Sequence[float]]] = None,
        batch_size: int = 128,
        *,
        session: Optional[Session] = None,
    ) -> int:
        rows = self._chunk_rows(chunks, embeddings, batch_size)
        if not rows:
            return 0
        with self._write_session(session) as db:
            total = self._insert_rows(db, rows)
            self._bump_revision(db)
            db.flush()
        self._schedule_dimension_index(
            int(rows[0]["embedding_dim"]), external_session=session is not None
        )
        return total

    def replace_chunks_for_sources(
        self,
        chunks: Sequence[Any],
        sources: Sequence[str],
        on_commit: Optional[Any] = None,
        *,
        session: Optional[Session] = None,
    ) -> int:
        source_set = sorted({str(source) for source in sources if source})
        if not source_set:
            raise ValueError("replace_chunks_for_sources 需要至少一个 source")
        rows = self._chunk_rows(chunks, None, 128)
        with self._write_session(session) as db:
            self._advisory_lock_sources(db, source_set)
            for source in source_set:
                db.execute(
                    text(
                        "DELETE FROM rag_chunks WHERE collection_name = :c AND source = :s"
                    ),
                    {"c": self.collection_name, "s": source},
                )
            inserted = self._insert_rows(db, rows)
            if inserted or not chunks:
                self._bump_revision(db)
            if on_commit is not None:
                on_commit()
            db.flush()
        if inserted:
            self._schedule_dimension_index(
                int(rows[0]["embedding_dim"]), external_session=session is not None
            )
        return inserted

    def delete_by_ids(
        self, ids: Sequence[str], *, session: Optional[Session] = None
    ) -> int:
        values = [str(item) for item in (ids or []) if item]
        if not values:
            return 0
        with self._write_session(session) as db:
            if self.is_postgres:
                result = db.execute(
                    text(
                        "DELETE FROM rag_chunks WHERE collection_name = :c "
                        "AND id = ANY(:ids)"
                    ),
                    {"c": self.collection_name, "ids": values},
                )
            else:
                placeholders = ",".join(f":id{i}" for i in range(len(values)))
                params = {
                    "c": self.collection_name,
                    **{f"id{i}": value for i, value in enumerate(values)},
                }
                result = db.execute(
                    text(
                        f"DELETE FROM rag_chunks WHERE collection_name = :c "
                        f"AND id IN ({placeholders})"
                    ),
                    params,
                )
            count = int(result.rowcount or 0)
            if count:
                self._bump_revision(db)
            return count

    def _delete_matching(
        self,
        db: Session,
        where: Optional[Dict[str, Any]],
        *,
        sources: Optional[Sequence[str]] = None,
        ids: Optional[Sequence[str]] = None,
    ) -> int:
        if not where and not sources and not ids:
            raise ValueError("删除条件不能为空，避免误删")
        if not self.is_postgres:
            rows = db.execute(
                text("SELECT id, metadata, source FROM rag_chunks WHERE collection_name = :c"),
                {"c": self.collection_name},
            ).fetchall()
            id_set = set(map(str, ids or []))
            source_set = set(map(str, sources or []))
            delete_ids: List[str] = []
            for row in rows:
                cid = str(row[0])
                meta = _json_load(row[1], {})
                if id_set and cid not in id_set:
                    continue
                if source_set and str(row[2] or "") not in source_set:
                    continue
                if where and not _metadata_matches(meta, where):
                    continue
                delete_ids.append(cid)
            return self.delete_by_ids(delete_ids, session=db)

        where_sql, params = _bind_numbered_where(where)
        clauses = ["collection_name = :c"]
        params["c"] = self.collection_name
        if where_sql:
            clauses.append(f"({where_sql})")
        if sources:
            names: List[str] = []
            for index, source in enumerate(sources):
                name = f"src{index}"
                params[name] = str(source)
                names.append(f":{name}")
            clauses.append(f"source IN ({','.join(names)})")
        if ids:
            names = []
            for index, cid in enumerate(ids):
                name = f"cid{index}"
                params[name] = str(cid)
                names.append(f":{name}")
            clauses.append(f"id IN ({','.join(names)})")
        result = db.execute(
            text("DELETE FROM rag_chunks WHERE " + " AND ".join(clauses)), params
        )
        count = int(result.rowcount or 0)
        if count:
            self._bump_revision(db)
        return count

    def delete_by_metadata(
        self, where: Dict[str, Any], *, session: Optional[Session] = None
    ) -> int:
        if not where:
            raise ValueError("where 条件不能为空，避免误删")
        with self._write_session(session) as db:
            return self._delete_matching(db, where)

    def delete_by_sources(
        self, sources: Sequence[str], *, session: Optional[Session] = None
    ) -> int:
        values = [str(source) for source in (sources or []) if source]
        if not values:
            return 0
        with self._write_session(session) as db:
            return self._delete_matching(db, None, sources=values)

    def update_metadata_for_source(
        self,
        source: str,
        patch: Dict[str, Any],
        *,
        session: Optional[Session] = None,
    ) -> int:
        if not source or not patch:
            raise ValueError("source 与 patch 不能为空")
        clean_patch = _safe_metadata(patch)
        with self._write_session(session) as db:
            if self.is_postgres:
                result = db.execute(
                    text(
                        "UPDATE rag_chunks SET metadata = metadata || CAST(:patch AS jsonb), "
                        "updated_at = now() WHERE collection_name = :c AND source = :s"
                    ),
                    {
                        "patch": _json_dump(clean_patch),
                        "c": self.collection_name,
                        "s": str(source),
                    },
                )
                count = int(result.rowcount or 0)
            else:
                rows = db.execute(
                    text(
                        "SELECT id, metadata FROM rag_chunks "
                        "WHERE collection_name = :c AND source = :s"
                    ),
                    {"c": self.collection_name, "s": str(source)},
                ).fetchall()
                for row in rows:
                    merged = {**_json_load(row[1], {}), **clean_patch}
                    db.execute(
                        text(
                            "UPDATE rag_chunks SET metadata = :metadata, "
                            "updated_at = CURRENT_TIMESTAMP "
                            "WHERE collection_name = :c AND id = :id"
                        ),
                        {
                            "metadata": _json_dump(merged),
                            "c": self.collection_name,
                            "id": row[0],
                        },
                    )
                count = len(rows)
            if count:
                self._bump_revision(db)
            return count

    def upsert_chunk(
        self,
        chunk_id: str,
        *,
        text_value: str,
        metadata: Dict[str, Any],
        embedding: Optional[Sequence[float]] = None,
        session: Optional[Session] = None,
    ) -> int:
        vector = list(map(float, embedding)) if embedding is not None else None
        if vector is None:
            if self.embedding_model is None:
                raise RuntimeError("未配置 embedding 模型")
            encoded = self.embedding_model.encode([str(text_value)], batch_size=1)
            values = encoded.tolist() if hasattr(encoded, "tolist") else encoded
            vector = [float(value) for value in values[0]]
        if not vector:
            raise ValueError("embedding 不能为空")
        if self._dim is None:
            self._dim = len(vector)
        clean_md = _safe_metadata(metadata)
        row = {
            "collection": self.collection_name,
            "id": str(chunk_id),
            "source": str(clean_md.get("source") or clean_md.get("filepath") or "unknown"),
            "chunk_index": int(clean_md.get("chunk_index") or 0),
            "text": str(text_value or ""),
            "metadata": _json_dump(clean_md),
            "embedding": _vector_literal(vector),
            "embedding_dim": len(vector),
            "lexical": _lexical_document(str(text_value or "")),
        }
        with self._write_session(session) as db:
            self._insert_rows(db, [row])
            self._bump_revision(db)
            db.flush()
        self._schedule_dimension_index(
            len(vector), external_session=session is not None
        )
        return 1

    def _row_to_hit(self, row: Any, score: float = 1.0) -> Hit:
        metadata = _json_load(row[2], {})
        return Hit(
            id=str(row[0]),
            text=str(row[1] or ""),
            score=float(score),
            metadata=dict(metadata or {}),
        )

    def _sort_hits(self, hits: Iterable[Hit]) -> List[Hit]:
        indexed: List[Tuple[int, int, Hit]] = []
        for position, hit in enumerate(hits):
            try:
                index = int((hit.metadata or {}).get("chunk_index"))
            except (TypeError, ValueError):
                index = position
            indexed.append((index, position, hit))
        return [hit for _, _, hit in sorted(indexed, key=lambda item: (item[0], item[1]))]

    def _select_rows(
        self,
        *,
        db: Session,
        where: Optional[Dict[str, Any]] = None,
        sources: Optional[Sequence[str]] = None,
        ids: Optional[Sequence[str]] = None,
        limit: Optional[int] = None,
    ) -> List[Hit]:
        if not self.is_postgres:
            rows = db.execute(
                text("SELECT id, text, metadata, source FROM rag_chunks WHERE collection_name = :c"),
                {"c": self.collection_name},
            ).fetchall()
            source_set = set(map(str, sources or []))
            id_set = set(map(str, ids or []))
            hits: List[Hit] = []
            for row in rows:
                meta = _json_load(row[2], {})
                if source_set and str(row[3] or "") not in source_set:
                    continue
                if id_set and str(row[0]) not in id_set:
                    continue
                if where and not _metadata_matches(meta, where):
                    continue
                hits.append(Hit(id=str(row[0]), text=str(row[1] or ""), score=1.0, metadata=meta))
            hits = self._sort_hits(hits)
            return hits[: int(limit)] if limit else hits

        where_sql, params = _bind_numbered_where(where)
        clauses = ["collection_name = :c"]
        params["c"] = self.collection_name
        if where_sql:
            clauses.append(f"({where_sql})")
        if sources:
            names: List[str] = []
            for index, source in enumerate(sources):
                name = f"s{index}"
                params[name] = str(source)
                names.append(f":{name}")
            clauses.append(f"source IN ({','.join(names)})")
        if ids:
            names = []
            for index, cid in enumerate(ids):
                name = f"i{index}"
                params[name] = str(cid)
                names.append(f":{name}")
            clauses.append(f"id IN ({','.join(names)})")
        sql = (
            "SELECT id, text, metadata FROM rag_chunks WHERE "
            + " AND ".join(clauses)
            + " ORDER BY chunk_index ASC"
        )
        if limit:
            sql += " LIMIT :limit"
            params["limit"] = max(1, int(limit))
        rows = db.execute(text(sql), params).fetchall()
        return [self._row_to_hit(row) for row in rows]

    def get_by_sources(
        self,
        sources: List[str],
        where: Optional[Dict[str, Any]] = None,
        *,
        limit: Optional[int] = None,
    ) -> Dict[str, List[Hit]]:
        if not sources:
            return {}
        with self._read_session() as db:
            hits = self._select_rows(db=db, where=where, sources=sources)
        grouped: Dict[str, List[Hit]] = {}
        for hit in hits:
            source = str((hit.metadata or {}).get("source") or "")
            grouped.setdefault(source, []).append(hit)
        if limit:
            grouped = {key: value[: int(limit)] for key, value in grouped.items()}
        return grouped

    def get_by_source(
        self,
        source: str,
        where: Optional[Dict[str, Any]] = None,
        *,
        limit: Optional[int] = None,
    ) -> List[Hit]:
        with self._read_session() as db:
            return self._select_rows(db=db, where=where, sources=[source], limit=limit)

    def get_by_ids(
        self,
        ids: Sequence[str],
        where: Optional[Dict[str, Any]] = None,
        *,
        limit: Optional[int] = None,
    ) -> List[Hit]:
        if not ids:
            return []
        with self._read_session() as db:
            return self._select_rows(db=db, where=where, ids=list(ids), limit=limit)

    def _vector_search(
        self,
        db: Session,
        vector: Sequence[float],
        top_k: int,
        where: Optional[Dict[str, Any]],
    ) -> List[Hit]:
        dimension = len(vector)
        if not self.is_postgres:
            rows = db.execute(
                text(
                    "SELECT id, text, metadata, embedding_json FROM rag_chunks "
                    "WHERE collection_name = :c AND embedding_dim = :d"
                ),
                {"c": self.collection_name, "d": dimension},
            ).fetchall()
            scored: List[Hit] = []
            q_norm = math.sqrt(sum(value * value for value in vector)) or 1.0
            for row in rows:
                meta = _json_load(row[2], {})
                if where and not _metadata_matches(meta, where):
                    continue
                doc = list(map(float, _json_load(row[3], [])))
                if len(doc) != dimension:
                    continue
                dot = sum(a * b for a, b in zip(vector, doc))
                if self.distance_fn == "l2":
                    distance = math.sqrt(sum((a - b) ** 2 for a, b in zip(vector, doc)))
                    score = 1.0 / (1.0 + distance)
                elif self.distance_fn == "ip":
                    score = dot
                else:
                    d_norm = math.sqrt(sum(value * value for value in doc)) or 1.0
                    score = dot / (q_norm * d_norm)
                scored.append(
                    Hit(id=str(row[0]), text=str(row[1] or ""), score=float(score), metadata=meta)
                )
            return sorted(scored, key=lambda hit: -hit.score)[:top_k]

        where_sql, params = _bind_numbered_where(where)
        params.update(
            {
                "q": _vector_literal(vector),
                "c": self.collection_name,
                "d": dimension,
                "limit": max(1, int(top_k)),
            }
        )
        operator = {"l2": "<->", "ip": "<#>", "cosine": "<=>"}.get(
            self.distance_fn, "<=>"
        )
        distance_expr = (
            f"(embedding::vector({dimension})) {operator} "
            f"CAST(:q AS vector({dimension}))"
        )
        clauses = [
            "collection_name = :c",
            "embedding IS NOT NULL",
            "embedding_dim = :d",
        ]
        if where_sql:
            clauses.append(f"({where_sql})")
        rows = db.execute(
            text(
                f"SELECT id, text, metadata, {distance_expr} AS dist "
                "FROM rag_chunks WHERE "
                + " AND ".join(clauses)
                + f" ORDER BY {distance_expr} ASC LIMIT :limit"
            ),
            params,
        ).fetchall()
        hits: List[Hit] = []
        for row in rows:
            distance = float(row[3] or 0.0)
            if self.distance_fn == "l2":
                score = 1.0 / (1.0 + max(0.0, distance))
            elif self.distance_fn == "ip":
                score = -distance
            else:
                score = max(0.0, 1.0 - distance)
            hits.append(self._row_to_hit(row, score))
        return hits

    def _lexical_search(
        self,
        db: Session,
        query_text: str,
        top_k: int,
        where: Optional[Dict[str, Any]],
    ) -> List[Hit]:
        query_terms = set(tokenize_lexical(query_text))
        if not query_terms:
            return []
        if not self.is_postgres:
            rows = db.execute(
                text(
                    "SELECT id, text, metadata, lexical_text FROM rag_chunks "
                    "WHERE collection_name = :c"
                ),
                {"c": self.collection_name},
            ).fetchall()
            scored: List[tuple[float, Hit]] = []
            for row in rows:
                meta = _json_load(row[2], {})
                if where and not _metadata_matches(meta, where):
                    continue
                doc_terms = set(str(row[3] or "").split())
                overlap = len(query_terms & doc_terms)
                if overlap <= 0:
                    continue
                score = float(overlap) / (float(len(query_terms)) + 1.0)
                scored.append(
                    (
                        score,
                        Hit(id=str(row[0]), text=str(row[1] or ""), score=score, metadata=meta),
                    )
                )
            scored.sort(key=lambda item: -item[0])
            return [hit for _, hit in scored[:top_k]]

        terms = _lexical_query(query_text)
        if not terms:
            return []
        where_sql, params = _bind_numbered_where(where)
        params.update(
            {
                "c": self.collection_name,
                "terms": terms,
                "limit": max(1, int(top_k)),
            }
        )
        clauses = [
            "collection_name = :c",
            "lexical_tsv @@ to_tsquery('simple', :terms)",
        ]
        if where_sql:
            clauses.append(f"({where_sql})")
        rows = db.execute(
            text(
                "SELECT id, text, metadata, "
                "ts_rank_cd(lexical_tsv, to_tsquery('simple', :terms)) AS rank "
                "FROM rag_chunks WHERE "
                + " AND ".join(clauses)
                + " ORDER BY rank DESC LIMIT :limit"
            ),
            params,
        ).fetchall()
        hits: List[Hit] = []
        for row in rows:
            rank = float(row[3] or 0.0)
            hits.append(self._row_to_hit(row, rank / (1.0 + rank) if rank > 0 else 0.0))
        return hits

    def _fuse(
        self,
        vector_hits: List[Hit],
        lexical_hits: List[Hit],
        top_k: int,
    ) -> List[Hit]:
        rrf: Dict[str, float] = {}
        vectors = {hit.id: hit for hit in vector_hits}
        lexical = {hit.id: hit for hit in lexical_hits}
        for rank, hit in enumerate(vector_hits):
            rrf[hit.id] = rrf.get(hit.id, 0.0) + 1.0 / (60 + rank + 1)
        for rank, hit in enumerate(lexical_hits):
            rrf[hit.id] = rrf.get(hit.id, 0.0) + self.hybrid_bm25_weight / (
                60 + rank + 1
            )
        fused: List[Hit] = []
        for rank, cid in enumerate(
            sorted(rrf, key=lambda key: -rrf[key])[: max(1, int(top_k))]
        ):
            if cid in vectors:
                source = vectors[cid]
                metadata = dict(source.metadata or {})
                metadata.setdefault("_score_kind", "vector")
            else:
                source = lexical[cid]
                metadata = dict(source.metadata or {})
                metadata["_score_kind"] = "keyword"
            metadata["_fusion_rank"] = rank
            metadata["_fusion_score"] = float(rrf[cid])
            fused.append(
                Hit(
                    id=source.id,
                    text=source.text,
                    score=float(source.score),
                    metadata=metadata,
                )
            )
        return fused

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
        encoded = self.embedding_model.encode(query_texts, batch_size=len(query_texts))
        vectors = encoded.tolist() if hasattr(encoded, "tolist") else list(encoded)
        self._ensure_dimensions_indexed(len(vector) for vector in vectors)
        fetch_k = max(int(top_k), self.hybrid_fetch_k) if self.hybrid_enabled else int(top_k)
        results: List[List[Hit]] = []
        with self._read_session() as db:
            for index, query_text in enumerate(query_texts):
                vector = [float(value) for value in vectors[index]]
                vector_hits = self._vector_search(db, vector, fetch_k, where)
                vector_hits = [
                    hit for hit in vector_hits if hit.score >= float(score_threshold or 0.0)
                ]
                if self.hybrid_enabled:
                    lexical_text = (
                        keyword_queries[index]
                        if keyword_queries is not None
                        else query_text
                    )
                    lexical_hits = self._lexical_search(
                        db, str(lexical_text or query_text), fetch_k, where
                    )
                    combined = self._fuse(vector_hits, lexical_hits, int(top_k))
                else:
                    combined = vector_hits[: int(top_k)]
                results.append(combined)
        return results

    def query(
        self,
        query_text: str,
        top_k: int = 5,
        where: Optional[Dict[str, Any]] = None,
        score_threshold: float = 0.0,
        keyword_query: Optional[str] = None,
    ) -> List[Hit]:
        batch = self.query_batch(
            [query_text],
            top_k=top_k,
            where=where,
            score_threshold=score_threshold,
            keyword_queries=[keyword_query] if keyword_query is not None else None,
        )
        return batch[0] if batch else []

    def list_sources(
        self, where: Optional[Dict[str, Any]] = None
    ) -> List[Dict[str, Any]]:
        with self._read_session() as db:
            hits = self._select_rows(db=db, where=where)
        counts: Dict[str, int] = {}
        for hit in hits:
            source = str((hit.metadata or {}).get("source") or "unknown")
            counts[source] = counts.get(source, 0) + 1
        return [
            {"source": source, "chunks": count}
            for source, count in sorted(counts.items(), key=lambda item: -item[1])
        ]

    def has_doc_status_metadata(self) -> bool:
        with self._read_session() as db:
            if self.is_postgres:
                row = db.execute(
                    text(
                        "SELECT 1 FROM rag_chunks WHERE collection_name = :c "
                        "AND metadata ? 'doc_status' LIMIT 1"
                    ),
                    {"c": self.collection_name},
                ).first()
                return row is not None
            rows = db.execute(
                text("SELECT metadata FROM rag_chunks WHERE collection_name = :c"),
                {"c": self.collection_name},
            ).fetchall()
            return any("doc_status" in _json_load(row[0], {}) for row in rows)

    def count(self) -> int:
        with self._read_session() as db:
            row = db.execute(
                text("SELECT COUNT(*) FROM rag_chunks WHERE collection_name = :c"),
                {"c": self.collection_name},
            ).first()
        return int(row[0] if row else 0)

    def reset(self, *, session: Optional[Session] = None) -> None:
        with self._write_session(session) as db:
            db.execute(
                text("DELETE FROM rag_chunks WHERE collection_name = :c"),
                {"c": self.collection_name},
            )
            self._bump_revision(db)

    def health_check(self, query_probe: bool = True) -> Dict[str, Any]:
        try:
            with self._read_session() as db:
                db.execute(text("SELECT 1"))
                if self.is_postgres:
                    version = db.execute(
                        text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
                    ).scalar()
                    if not version:
                        raise VectorStoreHealthError("PostgreSQL 未安装 pgvector 扩展")
                else:
                    version = "sqlite-compat"
                count = int(
                    db.execute(
                        text("SELECT COUNT(*) FROM rag_chunks WHERE collection_name = :c"),
                        {"c": self.collection_name},
                    ).scalar()
                    or 0
                )
                dimensions = [
                    int(row[0])
                    for row in db.execute(
                        text(
                            "SELECT DISTINCT embedding_dim FROM rag_chunks "
                            "WHERE collection_name = :c AND embedding_dim IS NOT NULL"
                        ),
                        {"c": self.collection_name},
                    ).fetchall()
                ]
                can_query_probe = False
                if query_probe and dimensions and dimensions[0] > 0:
                    probe_vector = [1.0] + [0.0] * max(0, dimensions[0] - 1)
                    self._vector_search(db, probe_vector, 1, None)
                    can_query_probe = True
            expected = getattr(self.embedding_model, "dim", None)
            if expected and dimensions and int(expected) not in dimensions:
                raise VectorStoreHealthError(
                    f"向量维度不一致：collection={dimensions}, model={expected}"
                )
            return {
                "status": "healthy",
                "backend": self.backend_name,
                "shared": self.shared_storage,
                "transaction_mode": self.transaction_mode,
                "pgvector_version": str(version),
                "collection": self.collection_name,
                "collections": 1 if count else 0,
                "chunks": count,
                "dimensions": dimensions,
                "query_probe": can_query_probe,
            }
        except VectorStoreHealthError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise VectorStoreHealthError(f"统一 PostgreSQL 向量库探测失败: {exc}") from exc


__all__ = ["PgVectorStore", "tokenize_lexical"]
