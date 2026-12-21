"""多租户组件工厂。

按 user_id 隔离 Chroma collection、KG SQLite 和 Embedding 资源。
所有组件通过线程安全的单例模式管理，避免重复加载。

优化点（P4 - AI Engineer 审计后实施）：
- Chroma collection 命名增加哈希后缀，避免特殊字符问题
- 增加连接池健康检查
- 添加配置驱动的持久化目录
"""

from __future__ import annotations
import hashlib
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Set
from collections import OrderedDict
from threading import Lock

from src.utils import get_logger
from src.vector_store import ChromaStore, VectorStoreHealthError, hybrid_kwargs
from src.embeddings import EmbeddingModel
from src.kg.store import PostgresGraphStore, SQLiteGraphStore, create_kg_store

logger = get_logger("factories")


def _project_root() -> Path:
    """项目根目录（src/factories.py 的上两级），保证相对路径不依赖 CWD。"""
    return Path(__file__).resolve().parent.parent


def _runtime_data_dir() -> Path:
    """运行时数据目录；测试与容器可用 ``RAG_DATA_DIR`` 显式隔离。"""
    configured = os.getenv("RAG_DATA_DIR", "").strip()
    return Path(configured).resolve() if configured else _project_root() / "data"


def _sanitize_user_id(user_id: str) -> str:
    """将 user_id 转换为合法的 collection 名称后缀。

    Chroma collection 名称只允许字母数字下划线，长度限制在 64 字符内。
    """
    # 移除可能导致问题的字符，保留基本标识信息
    clean = hashlib.sha256(user_id.encode()).hexdigest()[:16]
    return f"u{clean}"


def _vector_backend(config: dict) -> str:
    raw = os.getenv("VECTOR_STORE_BACKEND", "").strip()
    if not raw:
        raw = str((config.get("vector_store") or {}).get("backend") or "chroma")
    backend = raw.strip().lower()
    if backend in {"pgvector", "pg", "postgres", "postgresql", "database"}:
        return "pgvector"
    if backend in {"chroma", "local", ""}:
        return "chroma"
    raise VectorStoreHealthError(f"不支持的向量库后端: {raw}")


def _kg_backend(config: dict) -> str:
    raw = os.getenv("KG_BACKEND", "").strip()
    if not raw:
        raw = str((config.get("knowledge_graph") or {}).get("backend") or "sqlite")
    backend = raw.strip().lower()
    if backend in {"postgres", "postgresql", "database", "sql"}:
        return "postgres"
    return backend or "sqlite"


def _configured_dsn_matches_main(configured_dsn: str) -> bool:
    """Unified transactions require pgvector to use the main database."""
    from sqlalchemy.engine import make_url

    from src.db.database import engine as main_engine

    raw = str(configured_dsn or "").strip()
    if raw.startswith("postgres://"):
        raw = "postgresql://" + raw[len("postgres://") :]
    try:
        configured = make_url(raw)
        main = main_engine.url
    except Exception:  # noqa: BLE001
        return False

    def _endpoint(url: Any) -> tuple[str, int, str]:
        return (
            str(url.host or "").lower(),
            int(url.port or 5432),
            str(url.database or ""),
        )

    return _endpoint(configured) == _endpoint(main)


class TenantAwareFactory:
    """多租户组件工厂，按 user_id 隔离资源。"""
    _lock = Lock()
    _chroma_stores: OrderedDict[str, Any] = OrderedDict()
    # user_id -> 其名下的 collection 全名集合（用于 cleanup 反查，
    # 因为 chroma_stores 的 key 是脱敏后的名字，无法从 user_id 直接匹配）
    _user_collections: Dict[str, Set[str]] = {}
    _kg_stores: Dict[str, Any] = {}
    _embedding: Optional[EmbeddingModel] = None
    _CHROMA_CACHE_MAX = int(os.getenv("RAG_CHROMA_CACHE_MAX", "32") or 32)

    @classmethod
    def get_embedding(cls, config: dict) -> Any:
        """获取全局共享的 Embedding 实例（只创建一次）。

        后端由 ``embedding.backend`` 决定（local / ollama / openai），
        见 :mod:`src.embeddings_provider`。

        **必须经由工厂创建**：直接构造 ``EmbeddingModel`` 会强制加载本地
        sentence-transformers（依赖 torch 2~3 GB），使 ollama / openai 后端
        形同虚设 —— 而多租户 API 走的正是这条路径。
        """
        if cls._embedding is None:
            with cls._lock:
                if cls._embedding is None:
                    from src.embeddings_provider import create_embedding

                    cls._embedding = create_embedding(config.get("embedding", {}))
        return cls._embedding

    @classmethod
    def _build_vector_store(
        cls, collection_name: str, config: dict, embedding: Any = None
    ) -> Any:
        backend = _vector_backend(config)
        embed = embedding if embedding is not None else cls.get_embedding(config)
        distance_fn = (config.get("vector_store") or {}).get("distance_fn", "cosine")
        hybrid = hybrid_kwargs(config.get("vector_store", {}))
        if backend == "pgvector":
            from src.db.database import SessionLocal, engine as main_engine
            from src.vector_store_pgvector import PgVectorStore

            if main_engine.dialect.name != "postgresql":
                raise VectorStoreHealthError(
                    "VECTOR_STORE_BACKEND=pgvector 需要主数据库 DATABASE_URL 指向 PostgreSQL；"
                    "当前主库为 SQLite，无法启用统一事务存储"
                )
            pg_dsn = str((config.get("vector_store") or {}).get("pgvector_dsn") or "").strip()
            if pg_dsn and not _configured_dsn_matches_main(pg_dsn):
                raise VectorStoreHealthError(
                    "vector_store.pgvector_dsn 与主 DATABASE_URL 不是同一个数据库；"
                    "统一事务模式要求向量与业务表共享同一 PostgreSQL 实例和库"
                )
            return PgVectorStore(
                collection_name=collection_name,
                embedding_model=embed,
                distance_fn=distance_fn,
                engine=main_engine,
                session_factory=SessionLocal,
                **hybrid,
            )
        persist_dir = (config.get("vector_store") or {}).get(
            "persist_directory", "data/chroma_db"
        )
        return ChromaStore(
            persist_directory=persist_dir,
            collection_name=collection_name,
            embedding_model=embed,
            distance_fn=distance_fn,
            **hybrid,
        )

    @classmethod
    def get_chroma_store(cls, user_id: str, config: dict) -> Any:
        """获取用户专属的向量库（按配置返回 Chroma 或统一 PgVectorStore）。

        collection_name 格式：{sanitized_user_id}_{base_collection_name}
        例如：u1a2b3c4d5e6f7g8h_chinese_rag_kb
        """
        safe_uid = _sanitize_user_id(user_id)
        base_name = f"{safe_uid}_{config['vector_store']['collection_name']}"
        from src.embeddings_provider import embedding_collection_name

        collection_name = embedding_collection_name(
            base_name, config.get("embedding", {})
        )

        with cls._lock:
            if collection_name in cls._chroma_stores:
                cls._chroma_stores.move_to_end(collection_name)
                return cls._chroma_stores[collection_name]

        built = cls._build_vector_store(collection_name, config)
        with cls._lock:
            if collection_name not in cls._chroma_stores:
                cls._chroma_stores[collection_name] = built
                cls._user_collections.setdefault(user_id, set()).add(collection_name)
            cls._chroma_stores.move_to_end(collection_name)
            while len(cls._chroma_stores) > cls._CHROMA_CACHE_MAX:
                cls._chroma_stores.popitem(last=False)
            return cls._chroma_stores[collection_name]

    @classmethod
    def get_chroma_store_by_name(cls, collection_name: str, config: dict) -> Any:
        """通过完整 collection_name 获取 ChromaStore（不隔离用户）。"""
        with cls._lock:
            if collection_name in cls._chroma_stores:
                cls._chroma_stores.move_to_end(collection_name)
                return cls._chroma_stores[collection_name]

        built = cls._build_vector_store(collection_name, config)
        with cls._lock:
            if collection_name not in cls._chroma_stores:
                cls._chroma_stores[collection_name] = built
            cls._chroma_stores.move_to_end(collection_name)
            while len(cls._chroma_stores) > cls._CHROMA_CACHE_MAX:
                cls._chroma_stores.popitem(last=False)
            return cls._chroma_stores[collection_name]

    @classmethod
    def evict_collection(cls, collection_name: str) -> None:
        """Drop one cached collection store after its rows were deleted."""
        with cls._lock:
            cls._chroma_stores.pop(collection_name, None)
            for collections in cls._user_collections.values():
                collections.discard(collection_name)

    @classmethod
    def get_kg_store(cls, user_id: str, config: dict) -> Any:
        """获取用户专属的图谱存储（共享 PostgreSQL 或本地 SQLite）。

        db_path 格式：{项目根}/data/kg_{user_id}.db
        """
        backend = _kg_backend(config)
        cache_key = f"{backend}:{user_id}"
        if cache_key not in cls._kg_stores:
            with cls._lock:
                if cache_key not in cls._kg_stores:
                    if backend == "postgres":
                        from src.db.database import SessionLocal, engine as main_engine

                        if main_engine.dialect.name != "postgresql":
                            raise RuntimeError(
                                "KG_BACKEND=postgres 需要主数据库指向 PostgreSQL"
                            )
                        cls._kg_stores[cache_key] = PostgresGraphStore(
                            tenant_id=user_id,
                            session_factory=SessionLocal,
                            engine=main_engine,
                        )
                    elif backend in {"sqlite", "local"}:
                        # 锚定项目根目录，避免受进程工作目录影响
                        db_path = _runtime_data_dir() / f"kg_{user_id}.db"
                        db_path.parent.mkdir(parents=True, exist_ok=True)
                        cls._kg_stores[cache_key] = SQLiteGraphStore(
                            db_path=str(db_path)
                        )
                    else:
                        kg_cfg = dict(config.get("knowledge_graph") or {})
                        kg_cfg["backend"] = backend
                        cls._kg_stores[cache_key] = create_kg_store(kg_cfg)
        return cls._kg_stores[cache_key]

    @classmethod
    def cleanup_user(cls, user_id: str, config: dict) -> None:
        """清理用户相关资源（删除 collection、KG DB 与内存缓存）。

        供账号注销 / 管理员删除用户时调用。注意必须删除 Chroma collection
        本身——只清内存缓存的话，用户的全部向量会永久残留在磁盘上。
        """
        safe_uid = _sanitize_user_id(user_id)
        with cls._lock:
            # 通过反查表 + 脱敏名兜底，收集该用户名下的全部 collection
            names: Set[str] = set(cls._user_collections.get(user_id, set()))
            for key in cls._chroma_stores:
                if key.startswith(f"{safe_uid}_"):
                    names.add(key)
            stores: List[ChromaStore] = [
                cls._chroma_stores.pop(name) for name in names if name in cls._chroma_stores
            ]
            cls._user_collections.pop(user_id, None)
            kg_stores = [
                cls._kg_stores.pop(key)
                for key in list(cls._kg_stores)
                if key.endswith(f":{user_id}")
            ]

        # 慢操作放在锁外：删除 collection 与关闭 KG 连接都是 IO
        for store in stores:
            try:
                if hasattr(store, "client") and hasattr(store, "collection"):
                    store.client.delete_collection(store.collection_name)
                elif hasattr(store, "reset"):
                    store.reset()
                    if getattr(store, "backend_name", "") == "pgvector":
                        from sqlalchemy import text

                        from src.db.database import engine as _main_engine

                        with _main_engine.begin() as conn:
                            conn.execute(
                                text(
                                    "DELETE FROM rag_collection_revisions "
                                    "WHERE collection_name = :c"
                                ),
                                {"c": store.collection_name},
                            )
                logger.info("已删除用户 %s 的 collection %s", user_id, store.collection_name)
            except Exception as exc:  # noqa: BLE001
                logger.warning("删除 collection %s 失败: %s", store.collection_name, exc)

        for kg_store in kg_stores:
            try:
                if isinstance(kg_store, PostgresGraphStore):
                    kg_store.clear()
                elif hasattr(kg_store, "close"):
                    kg_store.close()
            except Exception:  # noqa: BLE001
                pass

        # 仅本地 SQLite 图谱需要清理磁盘文件；PostgreSQL 数据已按租户删除。
        if any(isinstance(item, SQLiteGraphStore) for item in kg_stores):
            kg_db = _runtime_data_dir() / f"kg_{user_id}.db"
            if kg_db.exists():
                kg_db.unlink()

    @classmethod
    def reset(cls) -> None:
        """重置所有缓存（测试用）。"""
        with cls._lock:
            cls._chroma_stores.clear()
            cls._user_collections.clear()
            cls._kg_stores.clear()
            cls._embedding = None
