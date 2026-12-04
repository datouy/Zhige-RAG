"""Versioned, compressed checkpoints for durable ingestion jobs."""
from __future__ import annotations

import base64
import json
import zlib
from typing import Any, Dict, Iterable, List

from src.text_splitter import Chunk


CHECKPOINT_VERSION = 1
MAX_CHECKPOINT_BYTES = 32 * 1024 * 1024


class CheckpointError(ValueError):
    """Raised when persisted ingestion state is unsupported or corrupt."""


def encode_chunks(chunks: Iterable[Any]) -> str:
    payload = [
        {
            "text": str(getattr(chunk, "text", "") or ""),
            "index": int(getattr(chunk, "index", 0) or 0),
            "metadata": dict(getattr(chunk, "metadata", {}) or {}),
        }
        for chunk in chunks
    ]
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str).encode(
        "utf-8"
    )
    compressed = zlib.compress(raw, level=6)
    if len(compressed) > MAX_CHECKPOINT_BYTES:
        raise CheckpointError("入库 checkpoint 超过 32 MiB 上限")
    return base64.b64encode(compressed).decode("ascii")


def decode_chunks(archive: str) -> List[Chunk]:
    try:
        compressed = base64.b64decode(str(archive or ""), validate=True)
        raw_limit = MAX_CHECKPOINT_BYTES * 4
        decompressor = zlib.decompressobj()
        raw = decompressor.decompress(compressed, raw_limit + 1)
        if decompressor.unconsumed_tail or len(raw) > raw_limit:
            raise CheckpointError("入库 checkpoint 解压后超过大小上限")
        raw += decompressor.flush(raw_limit + 1 - len(raw))
        if not decompressor.eof or decompressor.unused_data or len(raw) > raw_limit:
            raise CheckpointError("入库 checkpoint 已损坏或超过大小上限")
        payload = json.loads(raw.decode("utf-8"))
    except CheckpointError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise CheckpointError("入库 checkpoint 已损坏或无法解压") from exc
    if not isinstance(payload, list):
        raise CheckpointError("入库 checkpoint 分块格式无效")
    chunks: List[Chunk] = []
    for item in payload:
        if not isinstance(item, dict) or not isinstance(item.get("metadata"), dict):
            raise CheckpointError("入库 checkpoint 包含无效分块")
        chunks.append(
            Chunk(
                text=str(item.get("text") or ""),
                index=max(0, int(item.get("index") or 0)),
                metadata=dict(item["metadata"]),
            )
        )
    return chunks


def build_checkpoint(
    *,
    stage: str,
    chunks: Iterable[Any] | None = None,
    data_report: Dict[str, Any] | None = None,
    docs: int = 0,
    result: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    chunk_list = list(chunks) if chunks is not None else None
    checkpoint: Dict[str, Any] = {
        "version": CHECKPOINT_VERSION,
        "stage": str(stage),
        "docs": max(0, int(docs or 0)),
        "data_report": dict(data_report or {}),
    }
    if chunk_list is not None:
        encoded = encode_chunks(chunk_list)
        checkpoint["chunks_archive"] = encoded
        checkpoint["chunk_count"] = len(chunk_list)
    if result is not None:
        checkpoint["result"] = dict(result)
    return checkpoint


def load_checkpoint(job: Dict[str, Any]) -> Dict[str, Any]:
    value = job.get("checkpoint")
    if not isinstance(value, dict) or not value:
        return {}
    if int(value.get("version") or 0) != CHECKPOINT_VERSION:
        raise CheckpointError("不支持的入库 checkpoint 版本")
    stage = str(value.get("stage") or "")
    if stage not in {"chunked", "upserted"}:
        raise CheckpointError("入库 checkpoint 阶段无效")
    return value


def checkpoint_chunks(checkpoint: Dict[str, Any]) -> List[Chunk]:
    archive = str(checkpoint.get("chunks_archive") or "")
    if not archive:
        raise CheckpointError("入库 checkpoint 缺少分块")
    chunks = decode_chunks(archive)
    expected = int(checkpoint.get("chunk_count") or 0)
    if expected and expected != len(chunks):
        raise CheckpointError("入库 checkpoint 分块数量不一致")
    return chunks


__all__ = [
    "CHECKPOINT_VERSION",
    "CheckpointError",
    "build_checkpoint",
    "checkpoint_chunks",
    "decode_chunks",
    "encode_chunks",
    "load_checkpoint",
]
