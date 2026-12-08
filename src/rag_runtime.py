"""Reusable RAG primitives, bounded pools and result types."""
from __future__ import annotations

import os
import re
import threading
import unicodedata
from dataclasses import dataclass, field
from datetime import timedelta, timezone
from typing import Any, Dict, List, Optional

from .bounded_executor import BoundedThreadPool, WorkPoolBackpressureError
from .circuit_breaker import CircuitBreakerOpenError
from .chinese_normalize import normalize_cjk
from .http_client import RemoteServiceError
from .llm_concurrency import LLMConcurrencyLimitError, LLMConcurrencyTimeoutError
from .retrieval_utils import (
    RetrievalUnavailableError,
)
from .utils import get_logger
from .vector_store import Hit

logger = get_logger("rag_runtime")


_RAG_WORK_POOL: Optional[BoundedThreadPool] = None
_RAG_WORK_POOL_LOCK = threading.Lock()
_STREAM_PRODUCER_POOL: Optional[BoundedThreadPool] = None
_STREAM_PRODUCER_POOL_LOCK = threading.Lock()


def _get_rag_work_pool() -> BoundedThreadPool:
    """Return one bounded fan-out pool shared by all RAG requests."""
    global _RAG_WORK_POOL
    if _RAG_WORK_POOL is None:
        with _RAG_WORK_POOL_LOCK:
            if _RAG_WORK_POOL is None:
                workers = max(1, min(32, int(os.getenv("RAG_WORKERS", "4") or 4)))
                pending = max(
                    workers,
                    min(256, int(os.getenv("RAG_MAX_PENDING", "64") or 64)),
                )
                timeout = max(
                    0.1,
                    float(os.getenv("RAG_QUEUE_TIMEOUT", "30") or 30),
                )
                _RAG_WORK_POOL = BoundedThreadPool(
                    max_workers=workers,
                    max_pending=pending,
                    queue_timeout=timeout,
                    thread_name_prefix="rag-fanout",
                )
    return _RAG_WORK_POOL


def _get_stream_producer_pool() -> BoundedThreadPool:
    """Return a bounded pool for synchronous pre-LLM stream producers."""
    global _STREAM_PRODUCER_POOL
    if _STREAM_PRODUCER_POOL is None:
        with _STREAM_PRODUCER_POOL_LOCK:
            if _STREAM_PRODUCER_POOL is None:
                workers = max(
                    1, min(32, int(os.getenv("RAG_STREAM_WORKERS", "4") or 4))
                )
                pending = max(
                    workers,
                    min(
                        256,
                        int(os.getenv("RAG_STREAM_MAX_PENDING", "64") or 64),
                    ),
                )
                timeout = max(
                    0.1,
                    float(os.getenv("RAG_STREAM_QUEUE_TIMEOUT", "30") or 30),
                )
                _STREAM_PRODUCER_POOL = BoundedThreadPool(
                    max_workers=workers,
                    max_pending=pending,
                    queue_timeout=timeout,
                    thread_name_prefix="rag-stream-producer",
                )
    return _STREAM_PRODUCER_POOL


def shutdown_rag_work_pool() -> None:
    """Stop accepting shared RAG fan-out work during application shutdown."""
    global _RAG_WORK_POOL
    with _RAG_WORK_POOL_LOCK:
        pool = _RAG_WORK_POOL
        _RAG_WORK_POOL = None
    if pool is not None:
        pool.shutdown(wait=False)
    global _STREAM_PRODUCER_POOL
    with _STREAM_PRODUCER_POOL_LOCK:
        stream_pool = _STREAM_PRODUCER_POOL
        _STREAM_PRODUCER_POOL = None
    if stream_pool is not None:
        stream_pool.shutdown(wait=False)

_CLIENT_TZ = timezone(timedelta(hours=8))
_MODEL_QUERY_RE = re.compile(
    r"(?:什么|哪些|哪种).{0,10}模型|用了.{0,8}模型|模型(?:名称|型号|选型)|"
    r"embedding|reranker",
    re.IGNORECASE,
)

# 进程级即时记忆单例从 memory 模块导入（SESSION_MEMORY），
# 供 ui / 脚本统一使用同一会话窗口。

# ----------------------------------------------------------------------
#  Constants
# ----------------------------------------------------------------------
# 检索为空 / 未命中时返回的兜底文本（P3.4 集中化）。
# 之前散落在 ``answer()`` / ``stream_answer()`` / ``async_answer()`` 三个
# 入口里；统一抽常量便于 i18n / 修改文案时只改一处。
FALLBACK_NO_HIT_ANSWER = "抱歉，根据当前知识库我没有找到相关信息。"

# LLM 调用默认超时（秒）
DEFAULT_LLM_TIMEOUT = 120.0
# 最大重试次数
DEFAULT_MAX_RETRIES = 2


def _safe_stream_error(exc: BaseException) -> Dict[str, Any]:
    """Build a retryable stream error without exposing endpoints or model names."""
    if isinstance(exc, RetrievalUnavailableError):
        code = "retrieval_backend_unavailable"
        message = "检索服务暂时不可用，请稍后重试"
    elif isinstance(exc, CircuitBreakerOpenError):
        code = "generation_circuit_open"
        message = "生成模型暂时不可用，请稍后重试或切换摘录模式"
    elif isinstance(exc, (LLMConcurrencyLimitError, WorkPoolBackpressureError)):
        code = "generation_capacity_exhausted"
        message = "生成服务当前繁忙，请稍后重试"
    elif isinstance(exc, LLMConcurrencyTimeoutError):
        code = "generation_queue_timeout"
        message = "等待生成服务超时，请稍后重试"
    elif isinstance(exc, TimeoutError):
        code = "generation_timeout"
        message = "生成请求超时，请稍后重试"
    elif isinstance(exc, RemoteServiceError):
        code = "generation_backend_unavailable"
        message = "生成依赖暂时不可用，请稍后重试或切换摘录模式"
    else:
        code = "internal_error"
        message = "问答处理失败，请稍后重试"
    return {"event": "error", "data": message, "code": code}

# 检索命中最低分兜底：向量相似度与 BM25 归一化分数不是同一量纲，固定高阈值会
# 把混合检索中真实的弱语义/关键词命中误判为空。默认仅拦截极低分，是否可答由
# 引用上下文和生成提示共同判断；需要严格拒答时可显式提高 retrieval.min_score。
DEFAULT_MIN_SCORE = 0.15

# 纯关键词召回时的最低分门槛（只在"一个向量命中都没有"时才生效）。
# 关键词分 s/(1+s) 天然虚高（命中词越多、文档越长分数越高），所以门槛
# 必须比语义阈值更高，否则"字面沾边但毫不相关"的长文档会轻松越过门槛，
# 让系统在没真正匹配上的问题上硬答。
DEFAULT_KEYWORD_MIN_SCORE = 0.60

# 检索条数的兜底默认值（配置里 retrieval.top_k 缺失时用）。
# 与 config/config.yaml 的 retrieval.top_k 保持一致（8）。
DEFAULT_TOP_K = 8

# 检索结果短 TTL 缓存（秒）：相同查询在窗口内复用，降低重复的 embedding 编码与
# 向量检索开销。缓存键含 collection 名，多知识库/多租户之间不会串数据。
RETRIEVAL_CACHE_TTL_SECONDS = 15.0
RETRIEVAL_CACHE_MAX_ENTRIES = 200

# d1 决策"检索充分性"判定指令（noul 原语）。生成前先问一句"这些片段够不够回答"，
# 不够就跳过生成直接拒答——用一次毫秒级决策省掉一次自回归生成，也从源头掐掉
# "没检索到却硬编"的幻觉。这是文章"单次前向决策替代逐 token 生成"的直接落地。
RETRIEVAL_SUFFICIENCY_INSTRUCTION = (
    "判断给出的「候选片段」是否包含足以回答「问题」的信息。"
    "只有当片段确实涵盖了回答问题所需的关键内容时才回答“是”；"
    "若片段只是沾边、缺失关键信息，或与问题无关，应回答“否”。"
)


_QUERY_FILLER_PREFIX_RE = re.compile(
    r"^(?:"
    r"请问一下|请问你|请问您|请问|"
    r"请帮我查一下|请帮我查查|请帮我查|请帮我看看|请帮我|请告诉我|"
    r"帮我查一下|帮我查查|帮我查|帮我看看|帮我看下|帮我|"
    r"麻烦告诉我|麻烦你帮我|麻烦你|麻烦您|麻烦|"
    r"我想问一下|我想问|我想知道|"
    r"想请教一下|想请教|"
    r"告诉我"
    r")[:：,，。\s]*"
)

def _strip_breadcrumb(text: str) -> str:
    """Remove a leading breadcrumb such as 【章节路径】 from display text."""
    s = (text or "").strip()
    if s.startswith("【"):
        end = s.find("】")
        if end != -1:
            s = s[end + 1 :].lstrip()
    return s


_SENTENCE_END = "。！？!?；;"


def _trim_snippet(text: str, max_chars: int = 200) -> str:
    """Make a citation snippet readable: collapse whitespace and end on a full sentence."""
    s = _strip_breadcrumb(text)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) <= max_chars:
        return s
    s = s[:max_chars]
    last = max(s.rfind(ch) for ch in _SENTENCE_END)
    if last > 0:
        s = s[: last + 1]
    return s


def normalize_query(query: str) -> str:
    """查询归一化：全角→半角（NFKC）、合并空白、剥离中文客套前缀。

    中文用户习惯带"请问 / 我想问 / 帮我查一下"等前缀，这些词对检索无
    信息量，还会稀释向量与 BM25 的关键词信号；先剥离再检索召回更准。
    """
    if not query:
        return query
    q = unicodedata.normalize("NFKC", query)
    q = normalize_cjk(q)
    q = _QUERY_FILLER_PREFIX_RE.sub("", q)
    return re.sub(r"\s+", " ", q).strip()


@dataclass
class RAGResult:
    """RAG 回答结果。

    ``verification`` 为可验证性报告（``src/verifier.verify_answer`` 产物），
    None 表示校验未启用或该路径未做校验。
    """

    answer: str
    sources: List[Dict[str, Any]] = field(default_factory=list)
    raw_hits: List[Hit] = field(default_factory=list)
    timings: Dict[str, float] = field(default_factory=dict)
    verification: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "answer": self.answer,
            "sources": self.sources,
            "timings": self.timings,
            "verification": self.verification,
        }


def _copy_result(res: RAGResult) -> RAGResult:
    """深拷贝一个 :class:`RAGResult`，用于缓存出入。

    为什么必须深拷贝：缓存命中时调用方会就地修改返回对象
    （``res.timings["cache_hit"] = True``、追加引用、改 metadata）。
    如果直接返回缓存里的那一份对象，第一次命中就把**缓存本身**改了：
    - timings 会被越写越乱（每次命中叠加一次统计）；
    - raw_hits 的 metadata 被改后，后续所有命中都带着上一次的脏数据；
    - 引用列表被外部追加后越滚越大。

    这里连 Hit 一起复制 —— Hit 本身是 dataclass，metadata 是可变 dict。
    """
    import copy as _copy

    try:
        return _copy.deepcopy(res)
    except Exception:
        # 深拷贝失败（比如塞了不可拷贝的对象）时，退到手工浅层重建：
        # 至少保证容器本身不是共享的。
        return RAGResult(
            answer=res.answer,
            sources=_copy.deepcopy(res.sources) if isinstance(res.sources, list) else list(res.sources or []),
            raw_hits=[
                Hit(id=h.id, text=h.text, score=h.score, metadata=dict(h.metadata or {}))
                for h in (res.raw_hits or [])
            ],
            timings=dict(res.timings or {}),
            verification=(
                _copy.deepcopy(res.verification)
                if isinstance(res.verification, dict)
                else res.verification
            ),
        )
