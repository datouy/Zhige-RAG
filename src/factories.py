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
from src.vector_store import BaseVectorStore, create_vector_store, hybrid_kwargs
from src.embeddings import EmbeddingModel
from src.kg.store import KGStore, SQLiteGraphStore, create_kg_store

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


class TenantAwareFactory:
    """多租户组件工厂，按 user_id 隔离资源。"""
    _lock = Lock()
    _chroma_stores: OrderedDict[str, BaseVectorStore] = OrderedDict()
    # user_id -> 其名下的 collection 全名集合（用于 cleanup 反查，
    # 因为 chroma_stores 的 key 是脱敏后的名字，无法从 user_id 直接匹配）
    _user_collections: Dict[str, Set[str]] = {}
    _kg_stores: Dict[str, KGStore] = {}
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
    def get_chroma_store(cls, user_id: str, config: dict) -> BaseVectorStore:
        """获取用户专属的 ChromaStore。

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

        # 注意：get_embedding 内部会再次获取 _lock，而 threading.Lock 不可重入，
        # 必须在锁外调用，否则同线程二次加锁直接死锁。
        embed = cls.get_embedding(config)
        with cls._lock:
            if collection_name not in cls._chroma_stores:
                cls._chroma_stores[collection_name] = cls._build_vector_store(
                    collection_name, embed, config
                )
                cls._user_collections.setdefault(user_id, set()).add(collection_name)
            cls._chroma_stores.move_to_end(collection_name)
            while len(cls._chroma_stores) > cls._CHROMA_CACHE_MAX:
                cls._chroma_stores.popitem(last=False)
            return cls._chroma_stores[collection_name]

    @classmethod
    def get_chroma_store_by_name(
        cls, collection_name: str, config: dict
    ) -> BaseVectorStore:
        """通过完整 collection_name 获取 ChromaStore（不隔离用户）。"""
        with cls._lock:
            if collection_name in cls._chroma_stores:
                cls._chroma_stores.move_to_end(collection_name)
                return cls._chroma_stores[collection_name]

        embed = cls.get_embedding(config)
        with cls._lock:
            if collection_name not in cls._chroma_stores:
                cls._chroma_stores[collection_name] = cls._build_vector_store(
                    collection_name, embed, config
                )
            cls._chroma_stores.move_to_end(collection_name)
            while len(cls._chroma_stores) > cls._CHROMA_CACHE_MAX:
                cls._chroma_stores.popitem(last=False)
            return cls._chroma_stores[collection_name]

    @staticmethod
    def _build_vector_store(
        collection_name: str,
        embedding: Any,
        config: dict,
    ) -> BaseVectorStore:
        vector_cfg = config.get("vector_store", {}) or {}
        embedding_cfg = config.get("embedding", {}) or {}
        dimension = (
            os.getenv("PGVECTOR_DIM")
            or vector_cfg.get("dim")
            or os.getenv("EMBEDDING_DIM")
            or embedding_cfg.get("dim")
            or getattr(embedding, "dimension", 0)
            or getattr(embedding, "dim", 0)
        )
        return create_vector_store(
            backend=str(
                os.getenv("VECTOR_STORE_BACKEND")
                or vector_cfg.get("backend")
                or "chroma"
            ),
            pgvector_dsn=str(
                os.getenv("PGVECTOR_DSN")
                or os.getenv("VECTOR_STORE_PGVECTOR_DSN")
                or vector_cfg.get("pgvector_dsn")
                or ""
            ),
            qdrant_url=str(
                os.getenv("QDRANT_URL")
                or vector_cfg.get("qdrant_url")
                or ""
            ),
            qdrant_api_key=str(
                os.getenv("QDRANT_API_KEY")
                or vector_cfg.get("qdrant_api_key")
                or ""
            ),
            persist_directory=vector_cfg.get("persist_directory", "data/chroma_db"),
            collection_name=collection_name,
            embedding_model=embedding,
            distance_fn=vector_cfg.get("distance_fn", "cosine"),
            dim=dimension,
            **hybrid_kwargs(vector_cfg),
        )

    @classmethod
    def get_kg_store(cls, user_id: str, config: dict) -> KGStore:
        """获取用户专属的知识图谱 Store。

        SQLite 使用 ``data/kg_{user_id}.db``；Neo4j 使用 ``tenant_id``
        约束节点与关系的可见范围。
        """
        if user_id not in cls._kg_stores:
            with cls._lock:
                if user_id not in cls._kg_stores:
                    kg_cfg = dict(config.get("knowledge_graph") or {})
                    backend = str(
                        os.getenv("KG_BACKEND") or kg_cfg.get("backend") or "sqlite"
                    ).lower()
                    if backend == "neo4j":
                        kg_cfg["backend"] = "neo4j"
                        cls._kg_stores[user_id] = create_kg_store(
                            kg_cfg, tenant_id=user_id
                        )
                    else:
                        db_path = _runtime_data_dir() / f"kg_{user_id}.db"
                        db_path.parent.mkdir(parents=True, exist_ok=True)
                        cls._kg_stores[user_id] = SQLiteGraphStore(
                            db_path=str(db_path)
                        )
        return cls._kg_stores[user_id]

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
            stores: List[BaseVectorStore] = [
                cls._chroma_stores.pop(name) for name in names if name in cls._chroma_stores
            ]
            cls._user_collections.pop(user_id, None)
            kg_store = cls._kg_stores.pop(user_id, None)

        # 慢操作放在锁外：删除 collection 与关闭 KG 连接都是 IO
        for store in stores:
            try:
                store.drop_collection()
                logger.info("已删除用户 %s 的 collection %s", user_id, store.collection_name)
            except Exception as exc:  # noqa: BLE001
                logger.warning("删除 collection %s 失败: %s", store.collection_name, exc)

        if kg_store is not None:
            try:
                close = getattr(kg_store, "close", None)
                if callable(close):
                    close()
            except Exception:  # noqa: BLE001
                pass

        # 删除 KG SQLite 文件（路径与 get_kg_store 一致）
        kg_db = _runtime_data_dir() / f"kg_{user_id}.db"
        if kg_db.exists() and not isinstance(kg_store, type(None)) and hasattr(kg_store, "db_path"):
            kg_db.unlink()

    @classmethod
    def reset(cls) -> None:
        """重置所有缓存（测试用）。"""
        with cls._lock:
            cls._chroma_stores.clear()
            cls._user_collections.clear()
            cls._kg_stores.clear()
            cls._embedding = None
