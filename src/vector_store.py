"""Chroma 向量数据库封装 - 优化版。

能力：
- 初始化持久化客户端
- 创建/获取 collection
- 批量写入 Document（带 embedding 与 metadata）
- 按查询检索 Top-K
- 批量检索（多 query 并行）
- 按 metadata 过滤
- 删除文档（按 id 或 metadata 条件）
- 统计信息（chunk 数、来源数）

优化点：
- BM25 实体感知多粒度分词（标识符 + jieba 词 + bigram）
- 自定义领域词典支持
- 混合检索 RRF 融合
- count() 结果缓存
"""

from __future__ import annotations

import hashlib
import logging
import math
import os
import re
import threading
import time
import uuid
import weakref
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from filelock import FileLock

from .embeddings import EmbeddingModel
from .utils import Timer, get_logger, resolve_path

logger = get_logger("vector_store")

_CHROMA_CLIENTS: Dict[str, Any] = {}
_CHROMA_CLIENT_LOCK = threading.Lock()


class _CrossProcessWriteLock:
    """串行化同一持久化目录的 Chroma 写操作。

    Chroma 的本机持久化目录只适合单写者。应用允许启动多个 worker，因此
    每次写 collection 时同时持有进程内可重入锁和文件锁，避免两个 worker
    同时 upsert/delete 造成 ``database is locked`` 或半写入状态。
    """

    def __init__(self, path: Any) -> None:
        self._thread_lock = threading.RLock()
        self._file_lock = FileLock(
            str(path),
            timeout=float(os.getenv("VECTOR_WRITE_LOCK_TIMEOUT", "120") or 120),
        )

    @contextmanager
    def locked(self):
        with self._thread_lock:
            with self._file_lock:
                yield


_WRITE_LOCKS: Dict[str, _CrossProcessWriteLock] = {}
_WRITE_LOCKS_GUARD = threading.Lock()


def _write_lock_for(persist_directory: Path) -> _CrossProcessWriteLock:
    key = str((persist_directory / ".chroma-write.lock").resolve())
    with _WRITE_LOCKS_GUARD:
        lock = _WRITE_LOCKS.get(key)
        if lock is None:
            lock = _CrossProcessWriteLock(key)
            _WRITE_LOCKS[key] = lock
        return lock


def get_shared_chroma_client(persist_directory: str) -> Any:
    """Return one persistent Chroma client per database directory.

    Chroma 1.x initializes its default tenant lazily. Creating several clients
    from the startup warmup and the first request at the same time can race and
    fail once with ``Could not connect to tenant default_tenant``. A shared,
    serialized client removes that race and avoids duplicate runtime state.
    """
    import chromadb
    from chromadb.config import Settings

    path = resolve_path(persist_directory).resolve()
    path.mkdir(parents=True, exist_ok=True)
    key = str(path)
    with _CHROMA_CLIENT_LOCK:
        client = _CHROMA_CLIENTS.get(key)
        if client is None:
            client = chromadb.PersistentClient(
                path=key,
                settings=Settings(
                    anonymized_telemetry=False,
                    allow_reset=False,
                ),
            )
            _CHROMA_CLIENTS[key] = client
        return client


class VectorStoreHealthError(RuntimeError):
    """向量库 collection 无法完成基础读写探测。"""


# ======================================================================
#  P1-4 向量库抽象：BaseStore 接口 + pgvector 选项
# ======================================================================
class BaseVectorStore:
    """向量库统一接口（Chroma / pgvector 共用）。

    RAGFlow/Dify 均用抽象层隔离 pg/vector 引擎，业务只依赖本接口，
    切换引擎无需改检索链路。新增引擎只需实现这 6 个方法。
    """

    def add_chunks(self, chunks, embeddings=None, batch_size: int = 128) -> int:  # pragma: no cover
        raise NotImplementedError

    def replace_chunks_for_sources(self, chunks, sources, on_commit=None) -> int:  # pragma: no cover
        raise NotImplementedError

    def query(
        self,
        query_text: str,
        top_k: int = 5,
        where=None,
        score_threshold: float = 0.0,
        keyword_query: Optional[str] = None,
    ):  # pragma: no cover
        raise NotImplementedError

    def delete_by_ids(self, ids) -> int:  # pragma: no cover
        raise NotImplementedError

    def delete_by_metadata(self, where) -> int:  # pragma: no cover
        raise NotImplementedError

    def update_metadata_for_source(self, source: str, patch: Dict[str, Any]) -> int:  # pragma: no cover
        raise NotImplementedError

    def count(self) -> int:  # pragma: no cover
        raise NotImplementedError


def create_vector_store(
    backend: str = "chroma",
    pgvector_dsn: str = "",
    qdrant_url: str = "",
    qdrant_api_key: str = "",
    **kwargs,
) -> "BaseVectorStore":
    """按 backend 创建向量库：chroma | pgvector | qdrant。

    未安装驱动或缺少连接配置时抛错，不静默回落，避免“以为切库成功
    实际还在 chroma”的数据分裂。
    """
    backend = (backend or "chroma").strip().lower()
    if backend in ("pgvector", "pg", "postgres"):
        if not pgvector_dsn:
            raise VectorStoreHealthError("backend=pgvector 但未配置 pgvector_dsn")
        try:
            from .vector_store_pgvector import PgVectorStore  # type: ignore
        except Exception as exc:  # noqa: BLE001
            raise VectorStoreHealthError(
                f"pgvector 后端不可用：{exc}（需 pip install psycopg[binary] pgvector）"
            ) from exc
        return PgVectorStore(dsn=pgvector_dsn, **kwargs)
    if backend == "qdrant":
        if not qdrant_url:
            raise VectorStoreHealthError("backend=qdrant 但未配置 qdrant_url")
        try:
            from .vector_store_qdrant import QdrantStore
        except Exception as exc:  # noqa: BLE001
            raise VectorStoreHealthError(
                f"Qdrant 后端不可用：{exc}（需 pip install qdrant-client）"
            ) from exc
        return QdrantStore(
            url=qdrant_url,
            api_key=qdrant_api_key,
            **kwargs,
        )
    # ``dim`` is a pgvector construction requirement. Chroma infers its
    # dimensionality from the embedding model, so passing the shared factory
    # dimension to Chroma made the default startup warmup fail at construction.
    kwargs.pop("dim", None)
    return ChromaStore(**kwargs)


def probe_collections(client: Any) -> Dict[str, Any]:
    """探测客户端中的全部 collection。

    ``collection.count()`` 仍可能读取缓存或只走轻量元数据。真实故障（例如
    Chroma 升级后 metadata segment 编码不兼容）通常要到 ``get()`` 才暴露，
    因此对非空 collection 额外读取一条最小记录。这里不改数据，也不会加载
    embedding 模型。
    """
    collections = list(client.list_collections())
    reports: List[Dict[str, Any]] = []
    chunks_total = 0
    for collection in collections:
        name = str(getattr(collection, "name", collection))
        try:
            count = int(collection.count())
            if count > 0:
                sample = collection.get(
                    limit=1, include=["metadatas"]
                )
                ids = sample.get("ids") or []
                if not ids:
                    raise VectorStoreHealthError("count > 0 但读取样本为空")
            chunks_total += count
            reports.append({"name": name, "status": "healthy", "chunks": count})
        except Exception as exc:
            reports.append(
                {
                    "name": name,
                    "status": "unhealthy",
                    "error": str(exc)[:500],
                }
            )

    failures = [item for item in reports if item["status"] != "healthy"]
    return {
        "status": "healthy" if not failures else "unhealthy",
        "collections": len(reports),
        "chunks": chunks_total,
        "details": reports,
        "errors": failures,
    }


# ----------------------------------------------------------------------
#  BM25 多粒度分词（优化版）
# ----------------------------------------------------------------------
# 
# 多粒度策略：
# 1. 完整词（jieba 精准分词）- 主要匹配
# 2. 双字 bigram - 召回主力
# 3. 单字 unigram - 兜底防漏检
#
# 自定义词典支持行业术语、专有名词等
#

TOKENIZER_VERSION = 2

_ASCII_ENTITY_RE = re.compile(
    r"(?<![A-Za-z0-9])([A-Za-z0-9](?:[A-Za-z0-9._+#/\-]*[A-Za-z0-9+#])?)(?![A-Za-z0-9])"
)
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_STANDARD_PREFIX_RE = re.compile(
    r"^(?:gb|iso|iec|ansi|astm|ieee|rfc|yy|ws|db|jt|hj|sj|jb|tsg)"
    r"(?:/[a-z0-9]+)?$"
)
_STANDARD_CONTINUATION_RE = re.compile(r"\s+(\d{2,}(?:[./_-]\d+)*)(?![A-Za-z0-9])")
_IDENTIFIER_PART_RE = re.compile(r"[a-z0-9]+")

# 中文停用词表（高频无区分力虚词）
_CJK_STOPWORDS = frozenset(
    "的 了 和 是 就 都 而 及 与 或 在 有 对 从 被 把 让 向 往 于 到 给 为 "
    "以 之 其 这 那 一个 一些 我们 你们 他们 她们 它们 什么 怎么 怎样 如何 "
    "以及 通过 对于 由于 因此 但是 可以 可能 进行 已经 关于 根据 按照 同时 "
    "另外 然后 所以 如果 虽然 并且 还是 只是 还有 等等 以上 以下 这些 那些 "
    "没有 是不是 为什么 多少 哪里 哪个 哪些 怎样 如何".split()
)

# jieba 探测状态
_JIEBA_STATE = "unknown"
_JIEBA_CUSTOM_WORDS: Set[str] = set()
_JIEBA_INITIALIZED = False
_TOKENIZER_SIGNATURE_CACHE: Optional[str] = None
_DICTIONARY_GENERATION = 0
_ACTIVE_BM25_STORES: "weakref.WeakSet[ChromaStore]" = weakref.WeakSet()
_ACTIVE_BM25_STORES_LOCK = threading.Lock()


def _is_transient_chroma_error(exc: BaseException) -> bool:
    """判断多进程持久化 Chroma 的已知短暂可见性/锁错误。"""
    message = str(exc).lower()
    markers = (
        "error finding id",
        "hnsw",
        "database is locked",
        "resource temporarily unavailable",
        "segment not found",
    )
    return any(marker in message for marker in markers)


def _query_chroma_with_retry(
    collection: Any,
    kwargs: Dict[str, Any],
    *,
    on_retry: Optional[Callable[[], Any]] = None,
) -> Any:
    """重试 Chroma 已知瞬态错误；确定性错误保持 fail-fast。"""
    attempts = 3
    current_collection = collection
    for attempt in range(attempts):
        try:
            return current_collection.query(**kwargs)
        except Exception as exc:
            if attempt + 1 >= attempts or not _is_transient_chroma_error(exc):
                raise
            delay = 0.05 * (2 ** attempt)
            logger.warning(
                "Chroma 查询遇到瞬态错误，%.2fs 后重试 (%s/%s): %s",
                delay,
                attempt + 2,
                attempts,
                exc,
            )
            if on_retry is not None:
                replacement = on_retry()
                if replacement is not None:
                    current_collection = replacement
            time.sleep(delay)
    raise AssertionError("unreachable")


def _init_jieba_with_custom_dict() -> None:
    """初始化 jieba 并加载自定义词典。"""
    global _JIEBA_STATE, _JIEBA_CUSTOM_WORDS, _JIEBA_INITIALIZED
    
    if _JIEBA_INITIALIZED:
        return
    _JIEBA_INITIALIZED = True
    
    try:
        import jieba
        jieba.setLogLevel(logging.ERROR)

        if not _JIEBA_CUSTOM_WORDS:
            dictionary = resolve_path("config/custom_dict.txt")
            if dictionary.exists():
                for line in dictionary.read_text(encoding="utf-8").splitlines():
                    word = line.strip()
                    if word and not word.startswith("#"):
                        _JIEBA_CUSTOM_WORDS.add(word)

        # 加载自定义词典
        for word in _JIEBA_CUSTOM_WORDS:
            jieba.add_word(word)
        
        _JIEBA_STATE = "on"
        if _JIEBA_CUSTOM_WORDS:
            logger.info(f"BM25 分词器：jieba + 自定义词典({len(_JIEBA_CUSTOM_WORDS)}词)")
        else:
            logger.info("BM25 分词器：jieba 精确模式")
    except ImportError:
        _JIEBA_STATE = "off"
        logger.info("BM25 分词器：jieba 未安装，回退 unigram+bigram")
    except Exception as exc:
        _JIEBA_STATE = "off"
        logger.warning(f"jieba 初始化失败: {exc}")


def _read_custom_dictionary(path: str = "config/custom_dict.txt") -> Set[str]:
    """读取去重后的自定义词典；热加载时文件必须存在。"""
    dictionary = resolve_path(path)
    if not dictionary.exists():
        raise FileNotFoundError(f"自定义词典不存在：{dictionary}")
    words: Set[str] = set()
    for line in dictionary.read_text(encoding="utf-8").splitlines():
        word = line.strip()
        if word and not word.startswith("#"):
            words.add(word)
    return words


def _tokenizer_signature() -> str:
    """返回分词算法、jieba 状态和词典内容的稳定指纹。"""
    global _TOKENIZER_SIGNATURE_CACHE
    if _TOKENIZER_SIGNATURE_CACHE:
        return _TOKENIZER_SIGNATURE_CACHE
    if not _JIEBA_INITIALIZED:
        _init_jieba_with_custom_dict()
    payload = "\n".join(
        [str(TOKENIZER_VERSION), _JIEBA_STATE]
        + sorted(_JIEBA_CUSTOM_WORDS)
    )
    _TOKENIZER_SIGNATURE_CACHE = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
    return _TOKENIZER_SIGNATURE_CACHE


def _invalidate_registered_bm25_indexes(discard_disk: bool = True) -> None:
    """词典/算法变化后，使进程内所有 collection 的 BM25 缓存失效。"""
    with _ACTIVE_BM25_STORES_LOCK:
        stores = list(_ACTIVE_BM25_STORES)
    for store in stores:
        try:
            store._invalidate_bm25(discard_disk=discard_disk)
        except Exception as exc:  # noqa: BLE001 - 单个 store 失效不能阻断热更新
            logger.warning("使 BM25 索引失效失败：%s", exc)


def reload_custom_dictionary(path: str = "config/custom_dict.txt") -> Dict[str, Any]:
    """热加载固定词典文件，并让所有已注册 collection 的 BM25 下次重建。

    jieba 的运行时词典是进程级全局状态。这里同时处理新增和删除词；
    若删除词需要彻底清理 jieba 内部缓存，仍建议在低峰期重启服务。
    """
    global _JIEBA_CUSTOM_WORDS, _JIEBA_INITIALIZED, _JIEBA_STATE
    global _TOKENIZER_SIGNATURE_CACHE, _DICTIONARY_GENERATION

    words = _read_custom_dictionary(path)
    previous = set(_JIEBA_CUSTOM_WORDS)
    try:
        import jieba

        jieba.setLogLevel(logging.ERROR)
        if not _JIEBA_INITIALIZED:
            _JIEBA_CUSTOM_WORDS = words
            _init_jieba_with_custom_dict()
        else:
            del_word = getattr(jieba, "del_word", None)
            if callable(del_word):
                for word in previous - words:
                    del_word(word)
            for word in words - previous:
                jieba.add_word(word)
            _JIEBA_CUSTOM_WORDS = words
            _JIEBA_STATE = "on"
        _JIEBA_INITIALIZED = True
    except ImportError:
        _JIEBA_CUSTOM_WORDS = words
        _JIEBA_STATE = "off"
        _JIEBA_INITIALIZED = True
    except Exception as exc:
        _JIEBA_CUSTOM_WORDS = words
        _JIEBA_STATE = "off"
        _JIEBA_INITIALIZED = True
        logger.warning("热加载自定义词典失败，BM25 将使用回退分词：%s", exc)

    _TOKENIZER_SIGNATURE_CACHE = None
    _DICTIONARY_GENERATION += 1
    signature = _tokenizer_signature()
    _invalidate_registered_bm25_indexes(discard_disk=True)
    result = {
        "word_count": len(words),
        "generation": _DICTIONARY_GENERATION,
        "signature": signature,
        "path": str(resolve_path(path)),
    }
    logger.info(
        "自定义词典已热加载：%d 词，generation=%d，signature=%s",
        len(words),
        _DICTIONARY_GENERATION,
        signature,
    )
    return result


def add_custom_words(words: List[str]) -> None:
    """添加自定义词典词汇（用于领域术语、专有名词等）。"""
    global _JIEBA_CUSTOM_WORDS, _TOKENIZER_SIGNATURE_CACHE, _DICTIONARY_GENERATION
    _JIEBA_CUSTOM_WORDS.update(words)
    if _JIEBA_INITIALIZED and _JIEBA_STATE == "on":
        import jieba

        for word in words:
            jieba.add_word(word)
    _TOKENIZER_SIGNATURE_CACHE = None
    _DICTIONARY_GENERATION += 1
    _invalidate_registered_bm25_indexes(discard_disk=True)
    logger.info(f"已添加 {len(words)} 个自定义词典词")


def _jieba_cut(seg: str) -> Optional[List[str]]:
    """用 jieba 精确模式切分 CJK 段。"""
    global _JIEBA_STATE, _JIEBA_INITIALIZED
    
    if not _JIEBA_INITIALIZED:
        _init_jieba_with_custom_dict()
    
    if _JIEBA_STATE != "on":
        return None
    
    import jieba
    return [w for w in jieba.lcut(seg) if w.strip() and w not in _CJK_STOPWORDS]


def _multi_granularity_tokens(seg: str) -> List[str]:
    """
    多粒度分词策略：
    1. jieba 完整词（有 jieba 时）
    2. 双字 bigram（始终补充，覆盖词典未收录的新词）
    3. 单字 unigram（仅无 jieba 时兜底）
    """
    words = _jieba_cut(seg)
    chars = list(seg)
    tokens = list(words or [])

    if words is None:
        for c in chars:
            if c not in _CJK_STOPWORDS:
                tokens.append(c)

    for i in range(len(chars) - 1):
        bigram = chars[i] + chars[i + 1]
        if bigram not in _CJK_STOPWORDS:
            tokens.append(bigram)

    return tokens


def _identifier_tokens(raw: str, continuation: Optional[str] = None) -> List[str]:
    """保留完整标识符，同时加入其可独立检索的组成部分。"""
    text = raw.lower()
    if continuation:
        text = f"{text} {continuation.lower()}"
    full = re.sub(r"\s+", "", text)
    tokens = [full]
    tokens.extend(_IDENTIFIER_PART_RE.findall(text))
    return tokens


def _tokenize(text: str) -> List[str]:
    """
    多粒度分词主函数。
    对中英文采用不同策略，输出去重。
    """
    tokens: List[str] = []
    seen: Set[str] = set()
    source = text or ""
    units: List[Tuple[int, int, str, bool]] = []
    for match in _ASCII_ENTITY_RE.finditer(source):
        units.append((match.start(), match.end(), match.group(1), True))
    for match in _CJK_RUN_RE.finditer(source):
        units.append((match.start(), match.end(), match.group(0), False))
    units.sort(key=lambda item: item[0])

    for _, end, seg, is_identifier in units:
        if is_identifier:
            continuation = None
            if _STANDARD_PREFIX_RE.fullmatch(seg.lower()):
                tail = _STANDARD_CONTINUATION_RE.match(source[end:])
                if tail:
                    continuation = tail.group(1)
            candidates = _identifier_tokens(seg, continuation)
        else:
            candidates = _multi_granularity_tokens(seg)
        for token in candidates:
            if token and token not in seen:
                tokens.append(token)
                seen.add(token)

    return tokens


class BM25Index:
    """内存 BM25 索引（k1/b 为标准参数）。

    优化：
    - 使用多粒度分词，提升中文检索召回率。
    - 线程安全：search / upsert / remove 用 RLock 互斥，避免查询与入库并发读写同一份 ids/metadatas/texts 时出现撕裂。
    - 维护 _id_to_pos 映射，避免每次检索重建 O(N) 的 id->位置 表。
    - 倒排索引 postings（term -> {doc_pos: tf}）替代 df+tfs 全表结构，
      使 search() 从 O(N) 全表扫描降为 O(查询词 x 命中文档数)。
    """

    def __init__(
        self, 
        ids: Sequence[str], 
        texts: Sequence[str], 
        metadatas: Sequence[Dict[str, Any]], 
        k1: float = 1.5, 
        b: float = 0.75,
        tokenizer_signature: Optional[str] = None,
    ) -> None:
        self._lock = threading.RLock()
        self.ids = list(ids)
        self.metadatas = list(metadatas)
        self.texts = list(texts)
        self.k1, self.b = k1, b
        self.tokenizer_signature = (
            tokenizer_signature
            if tokenizer_signature is not None
            else _tokenizer_signature()
        )
        self.docs_tokens: List[List[str]] = [_tokenize(t) for t in self.texts]
        self._id_to_pos: Dict[str, int] = {cid: i for i, cid in enumerate(self.ids)}
        self.N = len(self.ids)
        self.avgdl = (sum(len(d) for d in self.docs_tokens) / self.N) if self.N else 0.0
        self.postings: Dict[str, Dict[int, int]] = {}
        self.doc_lengths: List[int] = [len(d) for d in self.docs_tokens]
        self._rebuild_postings()

    def _rebuild_postings(self) -> None:
        """从 docs_tokens 全量重建倒排索引与统计（冷启动 / 批量删除后调用）。"""
        self.postings = {}
        self.doc_lengths = [len(tokens) for tokens in self.docs_tokens]
        for pos, tokens in enumerate(self.docs_tokens):
            for term, freq in Counter(tokens).items():
                self.postings.setdefault(term, {})[pos] = freq
        self.N = len(self.ids)
        self.avgdl = (
            sum(self.doc_lengths) / self.N
            if self.N
            else 0.0
        )

    def _remove_doc_from_postings(self, pos: int, tokens: Sequence[str]) -> None:
        for term in set(tokens):
            posting = self.postings.get(term)
            if posting is None:
                continue
            posting.pop(pos, None)
            if not posting:
                del self.postings[term]

    def _add_doc_to_postings(self, pos: int, tokens: Sequence[str]) -> None:
        for term, freq in Counter(tokens).items():
            self.postings.setdefault(term, {})[pos] = freq

    def _score(self, pos: int, q_terms: Set[str]) -> float:
        dl = self.doc_lengths[pos]
        norm = self.k1 * (1.0 - self.b + self.b * (dl / self.avgdl if self.avgdl else 0.0))
        total = 0.0
        for term in q_terms:
            posting = self.postings.get(term)
            if posting is None:
                continue
            f = posting.get(pos)
            if not f:
                continue
            df = len(posting)
            idf = math.log(1.0 + (self.N - df + 0.5) / (df + 0.5))
            total += idf * (f * (self.k1 + 1.0)) / (f + norm)
        return total

    def to_dict(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "ids": list(self.ids),
                "texts": list(self.texts),
                "metadatas": list(self.metadatas),
                "k1": self.k1,
                "b": self.b,
                "version": TOKENIZER_VERSION,
                "tokenizer_signature": self.tokenizer_signature,
            }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "BM25Index":
        return cls(
            ids=data.get("ids") or [],
            texts=data.get("texts") or [],
            metadatas=data.get("metadatas") or [],
            k1=float(data.get("k1", 1.5)),
            b=float(data.get("b", 0.75)),
            tokenizer_signature=str(data.get("tokenizer_signature") or ""),
        )

    def save(self, path: Any) -> None:
        """原子写：先写临时文件再 os.replace，避免进程被 kill 时留下半截 pkl。"""
        try:
            import os
            import pickle
            import tempfile

            p = str(path)
            directory = os.path.dirname(p) or "."
            os.makedirs(directory, exist_ok=True)
            data = self.to_dict()
            fd, tmp = tempfile.mkstemp(dir=directory, suffix=".tmp")
            try:
                with os.fdopen(fd, "wb") as f:
                    pickle.dump(data, f)
                os.replace(tmp, p)
            except Exception:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
        except Exception:
            pass

    @classmethod
    def load(
        cls,
        path: Any,
        expected_signature: Optional[str] = None,
    ) -> Optional["BM25Index"]:
        """读取索引；签名不匹配时在分词前直接拒绝旧 pickle。"""
        try:
            import os
            import pickle

            p = str(path)
            if not os.path.exists(p):
                return None
            with open(p, "rb") as f:
                data = pickle.load(f)
            if not isinstance(data, dict):
                return None
            if (
                expected_signature is not None
                and str(data.get("tokenizer_signature") or "") != expected_signature
            ):
                return None
            return cls.from_dict(data)
        except Exception:
            return None

    def upsert_documents(
        self,
        ids: Sequence[str],
        texts: Sequence[str],
        metadatas: Sequence[Dict[str, Any]],
    ) -> None:
        """增量覆盖指定 chunk，只更新受影响词的倒排索引，不再全量重建。"""
        with self._lock:
            for chunk_id, text, metadata in zip(ids, texts, metadatas):
                tokens = _tokenize(text)
                position = self._id_to_pos.get(chunk_id)
                if position is None:
                    position = len(self.ids)
                    self._id_to_pos[chunk_id] = position
                    self.ids.append(chunk_id)
                    self.texts.append(text)
                    self.metadatas.append(metadata)
                    self.docs_tokens.append([])
                    self.doc_lengths.append(0)
                else:
                    self.texts[position] = text
                    self.metadatas[position] = metadata
                    old_tokens = self.docs_tokens[position]
                    if old_tokens:
                        self._remove_doc_from_postings(position, old_tokens)
                self._add_doc_to_postings(position, tokens)
                self.docs_tokens[position] = tokens
                self.doc_lengths[position] = len(tokens)
            self.N = len(self.ids)
            self.avgdl = (
                sum(self.doc_lengths) / self.N
                if self.N
                else 0.0
            )

    def remove_ids(self, ids: Sequence[str]) -> None:
        """删除指定 chunk。删除是低频操作，紧凑化列表后全量重建倒排索引。"""
        remove = set(ids)
        if not remove:
            return
        with self._lock:
            kept = [
                index
                for index, chunk_id in enumerate(self.ids)
                if chunk_id not in remove
            ]
            self.ids = [self.ids[index] for index in kept]
            self.texts = [self.texts[index] for index in kept]
            self.metadatas = [self.metadatas[index] for index in kept]
            self.docs_tokens = [self.docs_tokens[index] for index in kept]
            self._id_to_pos = {cid: i for i, cid in enumerate(self.ids)}
            self._rebuild_postings()

    def search(
        self,
        query_text: str,
        top_k: int,
        where: Optional[Dict[str, Any]] = None,
    ) -> List[Tuple[str, float]]:
        """返回 [(chunk_id, bm25_score)]，按分数降序，最多 top_k 条。

        走倒排索引：只对「命中任一查询词」的文档打分，不再 O(N) 全表扫描。
        ``where`` 在候选收集阶段即生效，避免被过滤文档占满 top_k 后漏召回。
        """
        with self._lock:
            if not self.N:
                return []

            q_terms = set(_tokenize(query_text))
            if not q_terms:
                return []

            candidates: Set[int] = set()
            for term in q_terms:
                posting = self.postings.get(term)
                if posting:
                    candidates.update(posting.keys())
            if not candidates:
                return []

            scored: List[Tuple[int, float]] = []
            for pos in candidates:
                if where is not None and not _metadata_matches(self.metadatas[pos], where):
                    continue
                s = self._score(pos, q_terms)
                if s > 0:
                    scored.append((pos, s))

            scored.sort(key=lambda x: -x[1])
            return [
                (self.ids[pos], s)
                for pos, s in scored[: max(1, int(top_k))]
            ]

    def get_by_id(self, chunk_id: str) -> Optional[Tuple[str, Dict[str, Any]]]:
        """按 id 取 (text, metadata)；不存在返回 None。线程安全。"""
        with self._lock:
            position = self._id_to_pos.get(chunk_id)
            if position is None:
                return None
            return (self.texts[position], self.metadatas[position])

    def matching_ids(self, where: Optional[Dict[str, Any]]) -> List[str]:
        """返回满足 where 条件的 chunk id（线程安全）。"""
        with self._lock:
            if not where:
                return list(self.ids)
            return [
                self.ids[i]
                for i, metadata in enumerate(self.metadatas)
                if _metadata_matches(metadata, where)
            ]


@dataclass
class Hit:
    """检索命中结果。"""

    id: str
    text: str
    score: float
    metadata: Dict[str, Any]

    @property
    def fusion_rank(self) -> Optional[int]:
        """融合名次（RRF 序）。

        混合检索里 ``score`` 的量纲是**混合的**：向量侧是余弦相似度
        （0~1），关键词侧是 ``s / (1 + s)``（BM25 原始分的压缩），两者
        不可直接比较。RRF 融合用的是"名次"而不是"分数"，所以排序的真值
        应该是融合名次，而不是 ``score``。

        融合层会把 ``_fusion_rank`` 写进 metadata；这里做一次防御性读取，
        没有则返回 None（表示"未参与融合，保持原序"）。
        """
        v = self.metadata.get("_fusion_rank")
        try:
            return int(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    @property
    def score_kind(self) -> str:
        """``score`` 的语义类型：``vector`` / ``keyword`` / ``fusion``。"""
        return str(self.metadata.get("_score_kind") or "vector")

    def to_dict(self) -> Dict[str, Any]:
        return {"id": self.id, "text": self.text, "score": self.score, "metadata": self.metadata}


def _make_id(source: str, page: int, chunk_index: int, part: str = "") -> str:
    """生成稳定 id；``part`` 区分同一页内的正文、表格和图片区域。"""
    raw = f"{source}|{page}|{chunk_index}" + (f"|{part}" if part else "")
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def _chunk_storage_id(source: str, page: int, chunk_index: int, metadata: Dict[str, Any]) -> str:
    part = str(
        metadata.get("chunk_part")
        or metadata.get("table_id")
        or metadata.get("asset_id")
        or ""
    )
    return _make_id(source, page, chunk_index, part)


def build_security_where(
    extra_where: Optional[Dict[str, Any]] = None,
    status_filter: bool = True,
    acl_groups: Optional[Sequence[str]] = None,
) -> Optional[Dict[str, Any]]:
    """构造数据层安全过滤条件（Chroma where 语法）。"""
    clauses: List[Dict[str, Any]] = []
    if status_filter:
        clauses.append({"doc_status": "active"})
    if acl_groups:
        # ACL metadata is stored as a comma-separated set (e.g. "hr,legal").
        # Chroma's $in compares whole scalar values and would therefore hide
        # every document shared with more than one group. The dedicated
        # operator is interpreted as set intersection by both backends.
        clauses.append({"acl": {"$contains_any": [str(g) for g in acl_groups]}})
    if extra_where:
        clauses.append(extra_where)
    if not clauses:
        return None
    if len(clauses) == 1:
        return clauses[0]
    return {"$and": clauses}


def hybrid_kwargs(vs_cfg: Dict[str, Any]) -> Dict[str, Any]:
    """从 vector_store 配置段构造 ChromaStore 的混合检索参数。"""
    h = (vs_cfg or {}).get("hybrid") or {}
    return {
        "hybrid_enabled": bool(h.get("enabled", False)),
        "hybrid_fetch_k": int(h.get("fetch_k", 20)),
        "hybrid_bm25_weight": float(h.get("bm25_weight", 0.5)),
    }


def _metadata_matches(metadata: Dict[str, Any], where: Optional[Dict[str, Any]]) -> bool:
    """判断一条 metadata 是否满足 Chroma 的 ``where`` 条件。

    只覆盖本项目实际会生成的算子：``=`` / ``$eq`` / ``$ne`` / ``$in`` / ``$nin``
    以及 ``$and`` / ``$or`` 组合（见 :func:`build_security_where`）。

    **认不出来就返回 False（fail-closed）**：宁可少一条关键词召回，也不能让被
    ``doc_status`` / ``acl`` 排除掉的文档从关键词这一路溜回结果里。
    """
    if not where:
        return True
    meta = metadata or {}
    for key, cond in where.items():
        if key == "$and":
            if not all(_metadata_matches(meta, c) for c in (cond or [])):
                return False
            continue
        if key == "$or":
            if not any(_metadata_matches(meta, c) for c in (cond or [])):
                return False
            continue
        if key.startswith("$"):
            return False  # 不认识的顶层算子：保守排除
        value = meta.get(key)
        if isinstance(cond, dict):
            if len(cond) != 1:
                return False
            op, operand = next(iter(cond.items()))
            seq = operand if isinstance(operand, (list, tuple, set)) else None
            if op == "$eq":
                ok = value == operand
            elif op == "$ne":
                ok = value != operand
            elif op == "$in":
                if key == "acl":
                    entries = _acl_entries(value)
                    ok = seq is not None and ("*" in entries or any(item in seq for item in entries))
                else:
                    ok = seq is not None and value in seq
            elif op == "$nin":
                if key == "acl":
                    entries = _acl_entries(value)
                    ok = seq is not None and "*" not in entries and not any(
                        item in seq for item in entries
                    )
                else:
                    ok = seq is not None and value not in seq
            elif op == "$contains_any":
                if key != "acl":
                    return False
                entries = _acl_entries(value)
                ok = seq is not None and ("*" in entries or any(item in seq for item in entries))
            else:
                return False
            if not ok:
                return False
            continue
        if value != cond:
            return False
    return True


def _acl_entries(value: Any) -> Set[str]:
    """Parse the persisted comma-separated ACL set without loosening it."""
    if value is None:
        return set()
    if isinstance(value, (list, tuple, set)):
        return {str(item).strip() for item in value if str(item).strip()}
    return {item.strip() for item in str(value).split(",") if item.strip()}


def _where_requires_postfilter(where: Optional[Dict[str, Any]]) -> bool:
    if not where:
        return False
    if not isinstance(where, dict):
        return True
    for key, condition in where.items():
        if key in {"$and", "$or"}:
            if any(_where_requires_postfilter(item) for item in (condition or [])):
                return True
            continue
        if isinstance(condition, dict) and "$contains_any" in condition:
            return True
    return False


def _backend_where(where: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Remove set-intersection ACL clauses that Chroma cannot express.

    Returned rows are always checked again with :func:`_metadata_matches`.
    Under ``$or`` the clause cannot be removed safely, so no backend filter is
    sent and the full post-filter remains the security boundary.
    """
    if not where:
        return None
    if not isinstance(where, dict):
        raise ValueError("where 必须是字典")
    if "$and" in where and len(where) == 1:
        parts = [_backend_where(item) for item in (where.get("$and") or [])]
        kept = [item for item in parts if item]
        if not kept:
            return None
        return kept[0] if len(kept) == 1 else {"$and": kept}
    if "$or" in where and len(where) == 1:
        if _where_requires_postfilter(where):
            return None
        return where
    backend: Dict[str, Any] = {}
    for key, condition in where.items():
        if key.startswith("$"):
            raise ValueError(f"不支持的顶层过滤算子: {key}")
        if isinstance(condition, dict) and "$contains_any" in condition:
            continue
        backend[key] = condition
    return backend or None


class ChromaStore(BaseVectorStore):
    """Chroma 向量库封装。"""

    def __init__(
        self,
        persist_directory: str = "data/chroma_db",
        collection_name: str = "chinese_rag_kb",
        embedding_model: Optional[EmbeddingModel] = None,
        distance_fn: str = "cosine",
        hybrid_enabled: bool = False,
        hybrid_fetch_k: int = 20,
        hybrid_bm25_weight: float = 0.5,
    ) -> None:
        try:
            import chromadb  # noqa: F401
        except ImportError as exc:
            raise ImportError("未安装 chromadb，请运行 `pip install chromadb`") from exc

        self.persist_directory = resolve_path(persist_directory)
        self.persist_directory.mkdir(parents=True, exist_ok=True)
        self.collection_name = collection_name
        self._write_lock = _write_lock_for(self.persist_directory)
        self._reopen_lock = threading.Lock()
        self._revision_path = self.persist_directory / (
            f".{collection_name}.revision"
        )
        self._revision_token = self._read_revision_token()

        self.client = get_shared_chroma_client(str(self.persist_directory))

        if embedding_model is None:
            logger.info("未提供 embedding_model，使用默认的 Chroma 内置 embedding")
            self.embedding_model = None
        else:
            self.embedding_model = embedding_model

        distance_map = {"cosine": "cosine", "l2": "l2", "ip": "ip"}
        self.distance_fn = distance_map.get(distance_fn, "cosine")
        metadata_cfg = {"hnsw:space": self.distance_fn}
        with self._write_lock.locked():
            self.collection = self.client.get_or_create_collection(
                name=collection_name,
                metadata=metadata_cfg,
            )
        logger.info("Chroma 集合已就绪：%s (当前 %d 条记录)", collection_name, self.collection.count())

        # count 缓存
        self._count_cache: Optional[int] = None
        self._count_cache_valid = False
        # 内容变更版本号：每次写/删递增，用于答案缓存键（替换等量文档也能失效）
        self._mutation_version = 0

        # 混合检索（BM25 + 向量 RRF 融合）
        self.hybrid_enabled = bool(hybrid_enabled)
        self.hybrid_fetch_k = max(int(hybrid_fetch_k), 1)
        # 关键词路在 RRF 里的权重：只做召回补充，不压过向量相似度
        # （取值理由见 _fuse_hybrid 的说明）
        self.hybrid_bm25_weight = max(0.0, float(hybrid_bm25_weight))
        self._bm25: Optional[BM25Index] = None
        self._bm25_lock = threading.RLock()
        self._bm25_force_rebuild = False
        # P1：BM25 磁盘持久化路径（与 collection 同目录，避免冷启全量 get+分词）
        self._bm25_path = self.persist_directory / f"bm25_{collection_name}.pkl"
        with _ACTIVE_BM25_STORES_LOCK:
            _ACTIVE_BM25_STORES.add(self)

    @property
    def lexical_signature(self) -> str:
        """当前词法算法与词典指纹，供检索缓存和 pickle 校验使用。"""
        return _tokenizer_signature()

    def _read_revision_token(self) -> str:
        try:
            return self._revision_path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            return ""

    def _sync_revision(self) -> bool:
        """同步其它 worker 发布的内容版本，避免 count/BM25 使用进程旧快照。"""
        token = self._read_revision_token()
        if not token or token == self._revision_token:
            return False
        self._mutation_version += 1
        # 只替换 Collection 包装对象仍会复用 PersistentClient 内部的旧 segment
        # 快照；跨 worker 新增或删除后可能表现为旧结果残留/Error finding id。
        # 因而在版本变化时重建客户端，并让 BM25 从同一份新快照重建。
        self._reopen_collection_after_transient_error()
        return True

    def _reopen_collection_after_transient_error(self) -> Any:
        """丢弃 Chroma 客户端的陈旧 HNSW 句柄并重新打开集合。

        多个 worker 各自持有 PersistentClient 时，写端完成 upsert 后，读端
        可能短暂保留旧 segment 句柄，表现为 ``Error finding id``。重复调用
        同一句柄不会自愈；必须在写锁内新建客户端和 Collection 对象。
        """
        key = str(self.persist_directory.resolve())
        with self._reopen_lock:
            with _CHROMA_CLIENT_LOCK:
                if _CHROMA_CLIENTS.get(key) is self.client:
                    _CHROMA_CLIENTS.pop(key, None)
                # Chroma 1.x 的 PersistentClient 仍通过进程级
                # SharedSystemClient 复用底层 System。只丢弃 Client
                # 包装对象会重新拿到同一个陈旧 HNSW 句柄，表现为持续
                # “Error finding id”。这里仅移除当前持久化目录的
                # System 缓存，让下一行构造出真正的新数据库连接。
                try:
                    from chromadb.api.shared_system_client import SharedSystemClient

                    identifier = str(getattr(self.client, "_identifier", key))
                    SharedSystemClient._identifier_to_system.pop(identifier, None)
                except (ImportError, AttributeError, TypeError):
                    logger.debug(
                        "当前 Chroma 版本无法清理共享 System 缓存", exc_info=True
                    )
            self.client = get_shared_chroma_client(key)
            self.collection = self.client.get_or_create_collection(
                name=self.collection_name,
                metadata={"hnsw:space": self.distance_fn},
            )
            self._revision_token = self._read_revision_token()
            self._count_cache_valid = False
            with self._bm25_lock:
                self._bm25 = None
                self._bm25_force_rebuild = True
        logger.info("已重新打开 Chroma 集合句柄：%s", self.collection_name)
        return self.collection

    @property
    def content_revision(self) -> str:
        """返回跨进程稳定的内容版本，供答案缓存键使用。"""
        self._sync_revision()
        return self._revision_token

    def health_check(self, query_probe: bool = True) -> Dict[str, Any]:
        """执行不会写数据的一致性探测，失败时抛出明确异常。"""
        report = probe_collections(self.client)
        report["active_collection"] = self.collection_name
        if report["status"] != "healthy":
            errors = "; ".join(
                f"{item['name']}: {item.get('error', 'unknown')}"
                for item in report["errors"][:3]
            )
            raise VectorStoreHealthError(errors or "向量库健康检查失败")

        target_collection = self.collection
        if query_probe and self.count() == 0:
            non_empty = next(
                (item for item in report.get("details", []) if item.get("chunks")),
                None,
            )
            if non_empty is not None:
                target_collection = self.client.get_collection(non_empty["name"])

        can_query_probe = query_probe and int(target_collection.count()) > 0
        if can_query_probe:
            try:
                sample = target_collection.get(limit=1, include=["embeddings"])
                embeddings = sample.get("embeddings")
                if embeddings is None or len(embeddings) == 0:
                    raise VectorStoreHealthError("无法读取已存向量")
                dimension = len(embeddings[0])
                expected_dim = getattr(self.embedding_model, "dim", None)
                if expected_dim and int(expected_dim) != dimension:
                    raise VectorStoreHealthError(
                        f"向量维度不一致：collection={dimension}, model={expected_dim}"
                    )
                # 使用非零探针向量验证 HNSW 查询路径，不触发模型加载。
                probe_vector = [1.0] + [0.0] * max(0, dimension - 1)
                target_collection.query(query_embeddings=[probe_vector], n_results=1)
            except Exception as exc:
                raise VectorStoreHealthError(
                    f"collection {target_collection.name} 查询探测失败: {exc}"
                ) from exc
        report["query_probe"] = bool(can_query_probe)
        return report

    def _invalidate_bm25(self, discard_disk: bool = False) -> None:
        """数据变更后使 BM25 索引失效（并尽力落盘，下次冷启直接复用）。"""
        lock = getattr(self, "_bm25_lock", None)
        if lock is None:
            return self._invalidate_bm25_unlocked(discard_disk)
        with lock:
            return self._invalidate_bm25_unlocked(discard_disk)

    def _invalidate_bm25_unlocked(self, discard_disk: bool) -> None:
        bm25_path = getattr(self, "_bm25_path", None)
        if discard_disk:
            try:
                if bm25_path:
                    resolve_path(bm25_path).unlink(missing_ok=True)
            except Exception:
                pass
        else:
            try:
                if self._bm25 is not None and bm25_path:
                    self._bm25.save(bm25_path)
            except Exception:
                pass
        self._bm25 = None

    def _ensure_bm25(self) -> BM25Index:
        self._sync_revision()
        if self._bm25 is None:
            # 并发首查时只允许一个线程构建索引，避免重复全量读取和分词。
            with self._bm25_lock:
                if self._bm25 is None:
                    # P1：优先读磁盘持久化，N 对不上再全量重建（万级以上冷启分钟级→秒级）
                    if not self._bm25_force_rebuild:
                        try:
                            cached = BM25Index.load(
                                getattr(self, "_bm25_path", "bm25.pkl"),
                                expected_signature=self.lexical_signature,
                            )
                            if cached is not None:
                                try:
                                    cur_n = int(self.collection.count())
                                except Exception:
                                    cur_n = -1
                                if cur_n < 0 or int(cached.N) == cur_n:
                                    self._bm25 = cached
                                    return self._bm25
                        except Exception:
                            pass
                    got = self.collection.get(include=["documents", "metadatas"])
                    self._bm25 = BM25Index(
                        ids=got.get("ids") or [],
                        texts=got.get("documents") or [],
                        metadatas=got.get("metadatas") or [],
                        tokenizer_signature=self.lexical_signature,
                    )
                    try:
                        self._bm25.save(getattr(self, "_bm25_path", "bm25.pkl"))
                    except Exception:
                        pass
                    self._bm25_force_rebuild = False
        return self._bm25

    def _fuse_hybrid(
        self,
        query_text: str,
        vector_hits: List[Hit],
        top_k: int,
        where: Optional[Dict[str, Any]] = None,
    ) -> List[Hit]:
        """向量命中与 BM25 命中做 RRF 倒数排名融合。

        ``where`` 必须**同时**作用在两条路上：向量侧交给 Chroma 过滤，关键词侧
        由 :func:`_metadata_matches` 过滤。此前只过滤了向量侧，于是被
        ``doc_status`` / ``acl`` 排除的文档会从 BM25 溜回结果 —— 既越权，也让
        无关文档拿到高分、把真正相关的内容挤出上下文。

        关键词路的权重由 ``hybrid.bm25_weight`` 控制（默认 0.5）。理由：本项目的
        中文分词是多粒度 unigram+bigram，BM25 分数是命中词条的累加、**没有做查询
        长度归一**，短查询下长文档极易拿高分 —— 实测一条 Node.js 面试题对
        「用的是什么模型 完成的是什么功能？」能排到关键词第 1，折算出的"相似度"
        0.90 压过了真正相关片段的 0.55。让它只做召回补充，才不至于颠倒是非。
        """
        vec_by_id = {h.id: h for h in vector_hits}
        rrf: Dict[str, float] = {}
        RRF_K = 60

        for rank, h in enumerate(vector_hits):
            rrf[h.id] = rrf.get(h.id, 0.0) + 1.0 / (RRF_K + rank + 1)

        bm = self._ensure_bm25()
        bm_score: Dict[str, float] = {}
        for rank, (cid, s) in enumerate(
            bm.search(query_text, top_k=self.hybrid_fetch_k, where=where)
        ):
            bm_score[cid] = s
            rrf[cid] = rrf.get(cid, 0.0) + self.hybrid_bm25_weight / (RRF_K + rank + 1)

        if not rrf:
            return vector_hits

        fused_ids = sorted(rrf, key=lambda cid: -rrf[cid])[: max(1, int(top_k))]

        hits: List[Hit] = []
        for rank, cid in enumerate(fused_ids):
            if cid in vec_by_id:
                h = vec_by_id[cid]
                md = dict(h.metadata or {})
                md["_fusion_rank"] = rank
                md["_fusion_score"] = float(rrf[cid])
                md.setdefault("_score_kind", "vector")
                hits.append(Hit(id=h.id, text=h.text, score=h.score, metadata=md))
                continue
            rec = bm.get_by_id(cid)
            if rec is None:
                continue
            text, md_src = rec
            s = bm_score.get(cid, 0.0)
            md = dict(md_src or {})
            md["_score_kind"] = "keyword"
            md["_fusion_rank"] = rank
            md["_fusion_score"] = float(rrf[cid])
            hits.append(
                Hit(
                    id=cid,
                    text=text,
                    score=(s / (1.0 + s)) if s > 0 else 0.0,
                    metadata=md,
                )
            )
        return hits

    def add_chunks(
        self,
        chunks: Sequence[Any],
        embeddings: Optional[Sequence[Sequence[float]]] = None,
        batch_size: int = 128,
    ) -> int:
        """批量写入分块。"""
        with self._write_lock.locked():
            return self._add_chunks_unlocked(
                chunks,
                embeddings=embeddings,
                batch_size=batch_size,
                publish_revision=True,
            )

    def _add_chunks_unlocked(
        self,
        chunks: Sequence[Any],
        embeddings: Optional[Sequence[Sequence[float]]] = None,
        batch_size: int = 128,
        publish_revision: bool = True,
    ) -> int:
        """在持有跨进程写锁时执行分批写入。"""
        chunks = list(chunks)
        if not chunks:
            return 0

        total = 0
        for start in range(0, len(chunks), batch_size):
            batch = chunks[start:start + batch_size]
            unique: Dict[str, Dict[str, Any]] = {}
            
            for c in batch:
                md = dict(c.metadata or {})
                src = str(md.get("source") or md.get("filepath") or "unknown")
                page = int(md.get("page") or 1)
                cid = _chunk_storage_id(src, page, c.index, md)
                safe_md = {k: (v if isinstance(v, (str, int, float, bool)) else str(v)) for k, v in md.items()}
                # 落库时记住分块在文档内的原始序号。检索结果默认按相似度排序，
                # 直接拿它当上下文会把原文顺序打乱 —— 因果链、时间线都断了，
                # 模型只能做平行罗列。有了 chunk_index，_build_context 才能
                # 按原文顺序装配上下文（老索引没有该字段，保持原行为）。
                if "chunk_index" not in safe_md:
                    try:
                        safe_md["chunk_index"] = int(getattr(c, "index", 0) or 0)
                    except (TypeError, ValueError):
                        pass
                unique[cid] = {"text": c.text, "metadata": safe_md}

            ids = list(unique.keys())
            texts = [v["text"] for v in unique.values()]
            metadatas = [v["metadata"] for v in unique.values()]

            if embeddings is None:
                if self.embedding_model is None:
                    raise RuntimeError("未提供 embeddings 且未配置 embedding 模型")
                embeds = self.embedding_model.encode(texts, batch_size=batch_size).tolist()
            else:
                aligned: Dict[str, Sequence[float]] = {}
                for c, e in zip(batch, embeddings[start:start + batch_size]):
                    md = dict(c.metadata or {})
                    src = str(md.get("source") or md.get("filepath") or "unknown")
                    page = int(md.get("page") or 1)
                aligned[_chunk_storage_id(src, page, c.index, md)] = list(map(float, e))
                embeds = [list(map(float, aligned[i])) for i in ids]

            with Timer(f"chroma upsert x{len(batch)}"):
                self.collection.upsert(
                    ids=ids,
                    documents=texts,
                    embeddings=embeds,
                    metadatas=metadatas,
                )
            if self._bm25 is not None:
                self._bm25.upsert_documents(ids, texts, metadatas)
            else:
                self._invalidate_bm25(discard_disk=True)
            total += len(ids)

        self._invalidate_count_cache(invalidate_bm25=False)
        if self._bm25 is not None:
            self._bm25.save(self._bm25_path)
        if publish_revision:
            self._bump_mutation()
        logger.info("写入完成：%d 条", total)
        return total

    def replace_chunks_for_sources(
        self,
        chunks: Sequence[Any],
        sources: Sequence[str],
        on_commit: Optional[Callable[[], None]] = None,
    ) -> int:
        """先写新分块、再删旧分块，失败时恢复变更前的 collection。

        ``on_commit`` 用于把数据库台账更新纳入同一补偿边界：回调抛错时，
        本方法会恢复旧向量并删除本次新增的 chunk id，避免“向量已更新但台账
        仍是旧数据”的半成功状态。
        """
        chunks = list(chunks)
        source_set = sorted({str(source) for source in sources if source})
        if not chunks:
            if on_commit is not None:
                on_commit()
            return 0
        if not source_set:
            raise ValueError("replace_chunks_for_sources 需要至少一个 source")

        with self._write_lock.locked():
            where = {"source": {"$in": source_set}}
            old = self.collection.get(
                where=where,
                include=["documents", "metadatas", "embeddings"],
            )
            old_ids = [str(chunk_id) for chunk_id in (old.get("ids") or [])]
            old_id_set = set(old_ids)

            new_ids: List[str] = []
            for chunk in chunks:
                metadata = dict(chunk.metadata or {})
                source = str(
                    metadata.get("source")
                    or metadata.get("filepath")
                    or "unknown"
                )
                page = int(metadata.get("page") or 1)
                new_ids.append(_chunk_storage_id(source, page, chunk.index, metadata))
            new_id_set = set(new_ids)

            def _restore_old() -> None:
                new_only = list(new_id_set - old_id_set)
                if new_only:
                    self.collection.delete(ids=new_only)
                if old_ids:
                    # Chroma 1.5 no longer returns embeddings from get() even
                    # when requested. Rebuild the old vectors from the saved
                    # text instead of trusting a silently empty embeddings list.
                    old_documents = old.get("documents") or []
                    old_metadatas = old.get("metadatas") or []
                    from .text_splitter import Chunk

                    old_chunks = [
                        Chunk(
                            text=str(old_documents[index] or ""),
                            index=int((old_metadatas[index] or {}).get("chunk_index", index) or 0),
                            metadata=dict(old_metadatas[index] or {}),
                        )
                        for index in range(min(len(old_documents), len(old_metadatas)))
                    ]
                    if old_chunks:
                        self._add_chunks_unlocked(
                            old_chunks,
                            publish_revision=False,
                        )
                self._invalidate_count_cache()
                self._bump_mutation()

            try:
                inserted = self._add_chunks_unlocked(
                    chunks,
                    publish_revision=False,
                )
                stale_ids = list(old_id_set - new_id_set)
                if stale_ids:
                    self.collection.delete(ids=stale_ids)
                    if self._bm25 is not None:
                        self._bm25.remove_ids(stale_ids)
                        self._bm25.save(self._bm25_path)
                    self._invalidate_count_cache(invalidate_bm25=False)
                if on_commit is not None:
                    on_commit()
                self._bump_mutation()
                return inserted
            except Exception as exc:
                try:
                    _restore_old()
                except Exception as rollback_exc:
                    raise RuntimeError(
                        "分块写入失败，且旧数据恢复失败；请立即从 Chroma 备份恢复"
                        f"（sources={source_set}, write_error={exc}, "
                        f"rollback_error={rollback_exc})"
                    ) from exc
                raise

    def get_by_sources(
        self,
        sources: List[str],
        where: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, List[Hit]]:
        """批量读取多个来源文档的全部分块，单次 ``$in`` 查询，按 source 分组返回。

        与 :meth:`get_by_source` 语义一致：每组按 ``chunk_index`` 升序（即原文顺序）。
        调用方对每个命中 source 各调一次 ``get_by_source`` 是 N+1 查询 —— 一批命中
        来自多个文档时会放大为多次 Chroma 往返；这里合并为一次 ``$in``，多 worker /
        高并发问答时能显著减少往返次数。
        """
        if not sources:
            return {}
        filters: List[Dict[str, Any]] = [{"source": {"$in": list(sources)}}]
        if where:
            filters.append(where)
        combined = filters[0] if len(filters) == 1 else {"$and": filters}
        data = self.collection.get(
            where=_backend_where(combined), include=["documents", "metadatas"]
        )
        ids = data.get("ids") or []
        docs = data.get("documents") or []
        metas = data.get("metadatas") or []
        grouped: Dict[str, List[Hit]] = {}
        for i in range(len(ids)):
            meta = metas[i] if i < len(metas) else {}
            if not _metadata_matches(meta or {}, combined):
                continue
            src = str((meta or {}).get("source") or "")
            hit = Hit(id=ids[i], text=docs[i] or "", score=1.0, metadata=meta)
            grouped.setdefault(src, []).append(hit)
        # 每组按 chunk_index 升序；老索引缺该字段时保持存储顺序。
        for src, hits in grouped.items():
            if len(hits) <= 1:
                continue
            indices: List[Optional[int]] = []
            for hit in hits:
                try:
                    indices.append(int((hit.metadata or {}).get("chunk_index")))
                except (TypeError, ValueError):
                    indices.append(None)
            if all(index is not None for index in indices):
                grouped[src] = [
                    h for _, h in sorted(zip(indices, hits), key=lambda pair: pair[0])
                ]
        return grouped

    def get_by_source(self, source: str, where: Optional[Dict[str, Any]] = None) -> List[Hit]:
        """读取指定来源文档的全部分块，可叠加安全过滤条件。

        返回**按 chunk_index 升序**（即原文顺序）的分块：``collection.get``
        不保证顺序，拿乱序分块拼上下文会让"先说结论、后说原因"的叙述错位。
        老索引没有 ``chunk_index`` 字段时保持存储顺序不动。
        """
        filters: List[Dict[str, Any]] = [{"source": source}]
        if where:
            filters.append(where)
        combined = filters[0] if len(filters) == 1 else {"$and": filters}
        data = self.collection.get(
            where=_backend_where(combined), include=["documents", "metadatas"]
        )
        ids = data.get("ids") or []
        docs = data.get("documents") or []
        metas = data.get("metadatas") or []
        hits = [
            Hit(id=ids[i], text=docs[i] or "", score=1.0,
                metadata=metas[i] if i < len(metas) else {})
            for i in range(len(ids))
            if _metadata_matches(metas[i] if i < len(metas) else {}, combined)
        ]
        if len(hits) <= 1:
            return hits
        indices: List[Optional[int]] = []
        for hit in hits:
            try:
                indices.append(int((hit.metadata or {}).get("chunk_index")))
            except (TypeError, ValueError):
                indices.append(None)
        if all(index is not None for index in indices):
            hits = [h for _, h in sorted(zip(indices, hits), key=lambda pair: pair[0])]
        return hits

    def query(
        self,
        query_text: str,
        top_k: int = 5,
        where: Optional[Dict[str, Any]] = None,
        score_threshold: float = 0.0,
        keyword_query: Optional[str] = None,
    ) -> List[Hit]:
        """检索 Top-K 命中文档。

        ``query_text`` 用于向量编码，可能包含 BGE 查询指令；
        ``keyword_query`` 是剥离指令后的原始检索词，专供 BM25。
        """
        if self.count() == 0:
            return []
        results = self.query_batch(
            [query_text],
            top_k=top_k,
            where=where,
            score_threshold=score_threshold,
            keyword_queries=[keyword_query] if keyword_query is not None else None,
        )
        return results[0] if results else []

    def query_batch(
        self,
        query_texts: List[str],
        top_k: int = 5,
        where: Optional[Dict[str, Any]] = None,
        score_threshold: float = 0.0,
        keyword_queries: Optional[List[str]] = None,
    ) -> List[List[Hit]]:
        """批量检索：多个 query 并行编码，一次 Chroma 调用返回。"""
        if not query_texts:
            return []
        if keyword_queries is not None and len(keyword_queries) != len(query_texts):
            raise ValueError("keyword_queries 与 query_texts 数量必须一致")

        if self.embedding_model is None:
            raise RuntimeError("当前未配置 embedding 模型，无法进行语义检索")

        # 一次批量编码所有 query
        with Timer(f"embedding encode x{len(query_texts)}"):
            q_vecs = self.embedding_model.encode(query_texts, batch_size=len(query_texts)).tolist()

        postfilter = _where_requires_postfilter(where)
        backend_where = _backend_where(where)
        requested = max(1, int(top_k))
        if postfilter:
            ceiling = max(
                requested,
                int(os.getenv("VECTOR_FILTER_FETCH_MAX", "2000") or 2000),
            )
            requested = min(
                ceiling,
                max(
                    requested * 20,
                    int(self.hybrid_fetch_k) if self.hybrid_enabled else 0,
                ),
            )
        kwargs: Dict[str, Any] = {
            "query_embeddings": q_vecs,
            "n_results": requested,
        }
        if backend_where:
            kwargs["where"] = backend_where

        with Timer(f"chroma batch query x{len(query_texts)}"):
            res = _query_chroma_with_retry(
                self.collection,
                kwargs,
                on_retry=self._reopen_collection_after_transient_error,
            )

        results: List[List[Hit]] = []
        for qi, query_text in enumerate(query_texts):
            ids = (res.get("ids") or [[]])[qi]
            docs = (res.get("documents") or [[]])[qi]
            metas = (res.get("metadatas") or [[]])[qi]
            dists = (res.get("distances") or [[]])[qi]

            hits: List[Hit] = []
            for i, _id in enumerate(ids):
                dist = float(dists[i]) if i < len(dists) else 0.0
                if self.distance_fn == "l2":
                    score = 1.0 / (1.0 + max(0.0, dist))
                elif self.distance_fn == "ip":
                    score = dist
                else:
                    score = max(0.0, 1.0 - dist)
                
                if score < score_threshold:
                    continue
                metadata = metas[i] if i < len(metas) else {}
                if where and not _metadata_matches(metadata, where):
                    continue
                hits.append(
                    Hit(
                        id=_id,
                        text=docs[i] if i < len(docs) else "",
                        score=score,
                        metadata=metadata,
                    )
                )
            
            if self.hybrid_enabled:
                lexical_query = (
                    keyword_queries[qi]
                    if keyword_queries is not None
                    else query_text
                )
                hits = self._fuse_hybrid(lexical_query, hits, top_k, where=where)
            results.append(hits[: max(1, int(top_k))])
        
        return results

    def _bump_mutation(self) -> None:
        self._mutation_version += 1
        token = (
            f"{time.time_ns()}-{os.getpid()}-{threading.get_ident()}-"
            f"{uuid.uuid4().hex[:8]}"
        )
        tmp = self._revision_path.with_name(
            f"{self._revision_path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
        )
        try:
            tmp.write_text(token, encoding="utf-8")
            os.replace(tmp, self._revision_path)
            self._revision_token = token
        except OSError as exc:
            logger.warning("向量内容版本发布失败（其它 worker 可能短暂使用旧缓存）: %s", exc)

    def _invalidate_count_cache(self, invalidate_bm25: bool = True) -> None:
        """写入/删除后调用，使 count 缓存失效。"""
        self._count_cache_valid = False
        if invalidate_bm25:
            self._invalidate_bm25()

    def delete_by_metadata(self, where: Dict[str, Any]) -> int:
        """按 metadata 条件删除文档，返回删除条数。"""
        if not where:
            raise ValueError("where 条件不能为空，避免误删")
        with self._write_lock.locked():
            matching_ids = self._bm25.matching_ids(where) if self._bm25 is not None else []
            before = self.collection.count()
            self.collection.delete(where=where)
            after = self.collection.count()
            deleted = before - after
            if self._bm25 is not None:
                self._bm25.remove_ids(matching_ids)
                self._bm25.save(self._bm25_path)
            else:
                self._invalidate_bm25(discard_disk=True)
            self._invalidate_count_cache(invalidate_bm25=False)
            self._bump_mutation()
        logger.info("按 %s 删除 %d 条", where, deleted)
        return deleted

    def update_metadata_for_source(self, source: str, patch: Dict[str, Any]) -> int:
        """更新同一来源的全部分块元数据，供状态切换等生命周期操作使用。"""
        if not source or not patch:
            raise ValueError("source 与 patch 不能为空")
        with self._write_lock.locked():
            data = self.collection.get(
                where={"source": {"$eq": source}}, include=["metadatas"]
            )
            ids = data.get("ids") or []
            if not ids:
                return 0
            metadatas = []
            for metadata in data.get("metadatas") or []:
                metadatas.append({**dict(metadata or {}), **patch})
            self.collection.update(ids=ids, metadatas=metadatas)
            # BM25 缓存携带旧状态；丢弃磁盘缓存，下一次查询按新 metadata 重建。
            self._invalidate_bm25(discard_disk=True)
            self._bump_mutation()
            return len(ids)

    def delete_by_ids(self, ids: Sequence[str]) -> int:
        if not ids:
            return 0
        with self._write_lock.locked():
            before = self.collection.count()
            self.collection.delete(ids=list(ids))
            after = self.collection.count()
            if self._bm25 is not None:
                self._bm25.remove_ids(ids)
                self._bm25.save(self._bm25_path)
            else:
                self._invalidate_bm25(discard_disk=True)
            self._invalidate_count_cache(invalidate_bm25=False)
            self._bump_mutation()
            return before - after

    def list_sources(
        self, where: Optional[Dict[str, Any]] = None
    ) -> List[Dict[str, Any]]:
        """列出满足安全条件的来源文档及其分块数。"""
        if self.count() == 0:
            return []
        kwargs: Dict[str, Any] = {"include": ["metadatas"]}
        backend_where = _backend_where(where)
        if backend_where:
            kwargs["where"] = backend_where
        data = self.collection.get(**kwargs)
        metas = [
            metadata
            for metadata in (data.get("metadatas") or [])
            if _metadata_matches(metadata or {}, where)
        ]
        agg: Dict[str, Dict[str, Any]] = {}
        for m in metas:
            src = str(m.get("source") or m.get("filepath") or "unknown")
            entry = agg.setdefault(src, {"source": src, "chunks": 0})
            entry["chunks"] += 1
        return sorted(agg.values(), key=lambda x: -x["chunks"])

    def has_doc_status_metadata(self) -> bool:
        """集合是否含有新版文档状态元数据。

        状态过滤回退只适用于完全没有 ``doc_status`` 的全部旧索引。只要集合
        中存在任意新版状态，就不能在 0 命中时撤掉状态条件，否则草稿或过期
        文档会在正常数据上重新可见。
        """
        if self.count() == 0:
            return False
        probe = self.collection.get(
            where={"doc_status": {"$in": ["active", "draft", "expired"]}},
            limit=1,
            include=[],
        )
        return bool(probe.get("ids"))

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
        postfilter = _where_requires_postfilter(combined)
        kwargs: Dict[str, Any] = {
            "where": _backend_where(combined),
            "include": ["documents", "metadatas"],
        }
        if not postfilter:
            kwargs.update(limit=max(1, int(limit)), offset=max(0, int(offset)))
        data = self.collection.get(**kwargs)
        ids = data.get("ids") or []
        docs = data.get("documents") or []
        metas = data.get("metadatas") or []
        hits = [
            Hit(
                id=ids[i],
                text=docs[i] or "",
                score=1.0,
                metadata=metas[i] if i < len(metas) else {},
            )
            for i in range(len(ids))
            if _metadata_matches(metas[i] if i < len(metas) else {}, combined)
        ]
        return hits[max(0, int(offset)) : max(0, int(offset)) + max(1, int(limit))]

    def get_chunk(
        self,
        chunk_id: str,
        where: Optional[Dict[str, Any]] = None,
    ) -> Optional[Hit]:
        kwargs: Dict[str, Any] = {
            "ids": [chunk_id],
            "include": ["documents", "metadatas"],
        }
        backend_where = _backend_where(where)
        if backend_where:
            kwargs["where"] = backend_where
        data = self.collection.get(**kwargs)
        ids = data.get("ids") or []
        if not ids:
            return None
        docs = data.get("documents") or []
        metas = data.get("metadatas") or []
        metadata = metas[0] if metas else {}
        if where and not _metadata_matches(metadata, where):
            return None
        return Hit(
            id=chunk_id,
            text=docs[0] if docs else "",
            score=1.0,
            metadata=metadata,
        )

    def update_chunk(
        self,
        chunk_id: str,
        text: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> bool:
        if self.embedding_model is None:
            raise RuntimeError("当前未配置 embedding 模型，无法更新分块")
        current = self.get_chunk(chunk_id)
        if current is None:
            return False
        merged = {**dict(current.metadata or {}), **dict(metadata or {})}
        vector = self.embedding_model.encode([text], batch_size=1).tolist()[0]
        self.collection.upsert(
            ids=[chunk_id],
            documents=[text],
            embeddings=[vector],
            metadatas=[merged],
        )
        if self._bm25 is not None:
            self._bm25.upsert_documents([chunk_id], [text], [merged])
        self._bump_mutation()
        return True

    def drop_collection(self) -> None:
        try:
            self.client.delete_collection(self.collection_name)
        except Exception as exc:  # noqa: BLE001 - already absent is success
            if "does not exist" not in str(exc).lower() and "not found" not in str(exc).lower():
                raise
        self._invalidate_bm25(discard_disk=True)

    def count(self) -> int:
        """返回分块总数（带缓存）。"""
        self._sync_revision()
        if self._count_cache_valid:
            return self._count_cache
        self._count_cache = self.collection.count()
        self._count_cache_valid = True
        return self._count_cache

    def reset(self) -> None:
        """清空当前集合（谨慎使用）。"""
        with self._write_lock.locked():
            self.client.delete_collection(self.collection_name)
            self.collection = self.client.get_or_create_collection(
                name=self.collection_name,
                metadata={"hnsw:space": "cosine"},
            )
            self._invalidate_count_cache()
            self._bump_mutation()
        logger.warning("集合 %s 已重置", self.collection_name)
