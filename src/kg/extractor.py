"""LLM-based knowledge graph extractor."""

from __future__ import annotations

import json
import re
import threading
import time
from typing import Dict, List, Optional, Tuple

from src.llm import LocalLLM
from src.kg.schema import Entity, Relation, Triple
from src.utils import get_logger

logger = get_logger("kg.extractor")


class KGExtractor:
    """Extract entities and relations from text using an LLM."""

    EXTRACT_PROMPT = """从以下文本中抽取实体和关系。

按 JSON 格式输出：
{
  "entities": [
    {"name": "实体名", "type": "Person/Organization/Location/Concept/Event", "description": "简短描述"}
  ],
  "relations": [
    {"source": "实体A", "target": "实体B", "type": "RELATION_TYPE", "description": "关系描述"}
  ]
}

只输出 JSON，不要其他内容。

文本：
{text}
"""

    def __init__(
        self,
        llm: LocalLLM,
        max_entities_per_chunk: int = 20,
        max_relations_per_chunk: int = 30,
        extract_timeout: float = 60.0,
        max_workers: int = 4,
        max_chunks: Optional[int] = None,
        total_timeout: float = 0.0,
    ) -> None:
        self.llm = llm
        self.max_entities = max_entities_per_chunk
        self.max_relations = max_relations_per_chunk
        # 单次抽取超时（秒）。本地 1.5B 模型 10 秒经常跑不完，默认放宽到 60。
        self.extract_timeout = extract_timeout
        self.max_workers = max(1, int(max_workers))
        self.max_chunks = max_chunks
        self.total_timeout = max(0.0, float(total_timeout))
        # 有界并发：超时后底层 LLM 调用仍在运行，用信号量限制同时在飞的任务数，
        # 避免批量建图时无限累积 daemon 线程并持续消耗模型并发。
        self._semaphore = threading.BoundedSemaphore(self.max_workers)

    def extract(self, text: str, source_doc: str = "") -> Tuple[List[Entity], List[Relation]]:
        """Extract entities and relations from a single text."""
        if not text or not text.strip():
            return [], []
        # 控制输入长度，避免超长文本打爆 prompt
        text = text.strip()
        if len(text) > 6000:
            text = text[:6000]
        # EXTRACT_PROMPT 内含 JSON 大括号，不能走 str.format，用替换注入
        prompt = self.EXTRACT_PROMPT.replace("{text}", text)

        # 有界并发：达到上限时直接放弃本块，避免超时任务无限累积继续消耗模型并发。
        if not self._semaphore.acquire(blocking=False):
            logger.warning("KG 抽取并发已达上限（%d），放弃本块", self.max_workers)
            return [], []

        holder: Dict[str, object] = {}

        def _run() -> None:
            try:
                holder["raw"] = self.llm.chat(
                    [{"role": "user", "content": prompt}], stream=False
                )
            except Exception as exc:  # noqa: BLE001
                holder["err"] = exc
            finally:
                self._semaphore.release()

        worker = threading.Thread(target=_run, daemon=True)
        worker.start()
        worker.join(timeout=max(1.0, float(self.extract_timeout)))
        if worker.is_alive():
            logger.warning("LLM 抽取超时（%ss），放弃本次结果", self.extract_timeout)
            return [], []
        if "err" in holder:
            logger.warning("LLM 抽取失败：%s", holder["err"])
            return [], []
        return self._parse_llm_output(holder.get("raw"))

    def extract_from_chunks(
        self, chunks: List[Dict]
    ) -> Tuple[List[Entity], List[Relation], List[Triple]]:
        """Extract from chunk list, return entities + relations + triples."""
        entities: List[Entity] = []
        relations: List[Relation] = []
        triples: List[Triple] = []
        if self.max_chunks is not None:
            chunks = chunks[: max(0, int(self.max_chunks))]
        deadline = time.monotonic() + self.total_timeout if self.total_timeout > 0 else None
        for chunk in chunks:
            if deadline is not None and time.monotonic() >= deadline:
                logger.warning("KG 抽取达到总时长上限，提前结束")
                break
            text = chunk.get("text") or chunk.get("content") or ""
            source_doc = chunk.get("source_doc") or chunk.get("metadata", {}).get("source", "")
            chunk_id = chunk.get("chunk_id") or chunk.get("id")
            ents, rels = self.extract(text=text, source_doc=source_doc)
            entities.extend(ents)
            relations.extend(rels)
            for r in rels:
                triples.append(
                    Triple(
                        subject=r.source,
                        predicate=r.type,
                        object=r.target,
                        source_doc=source_doc,
                        confidence=r.weight,
                        chunk_id=chunk_id,
                    )
                )
        return entities, relations, triples

    def _parse_llm_output(self, raw: str) -> Tuple[List[Entity], List[Relation]]:
        """Parse LLM output, tolerating common malformed JSON."""
        if not raw:
            return [], []
        cleaned = raw.strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?", "", cleaned, flags=re.IGNORECASE).strip()
            if cleaned.endswith("```"):
                cleaned = cleaned[:-3].strip()
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end == -1:
            return [], []
        candidate = cleaned[start : end + 1]
        try:
            data = json.loads(candidate)
        except json.JSONDecodeError:
            candidate = re.sub(r"(\w)\s*:\s*", lambda m: f'"{m.group(1)}":', candidate)
            try:
                data = json.loads(candidate)
            except json.JSONDecodeError:
                return [], []
        entities = []
        relations = []
        for item in data.get("entities", []) or []:
            try:
                entities.append(
                    Entity(
                        name=str(item.get("name", "")),
                        type=str(item.get("type", "Other")),
                        description=str(item.get("description", "") or ""),
                    )
                )
            except Exception:
                continue
        for item in data.get("relations", []) or []:
            try:
                relations.append(
                    Relation(
                        source=str(item.get("source", "")),
                        target=str(item.get("target", "")),
                        type=str(item.get("type", "")),
                        description=str(item.get("description", "") or ""),
                    )
                )
            except Exception:
                continue
        return entities, relations
