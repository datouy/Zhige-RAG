"""Atomically move a local single-node deployment to shared PostgreSQL.

The migration is an offline cutover tool.  It snapshots the SQLite databases
and the local Chroma directory first, then writes relational rows, terminal
job history, chunks/vectors/FTS fields, original-document blobs and knowledge
graph rows through one PostgreSQL transaction.  Any validation or insert
failure rolls the whole target transaction back; the local source remains
untouched and can still be used when the old deployment is started again.

The CLI intentionally accepts PostgreSQL only.  The ``target_engine`` and
``allow_sqlite_compat`` parameters exist so the rollback and data-fidelity
tests can exercise the same transaction with an isolated SQLite database.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import mimetypes
import os
import shutil
import sqlite3
import sys
import time
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from sqlalchemy import MetaData, create_engine, inspect, select, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.migrate_sqlite_to_postgres import (  # noqa: E402
    convert_value,
    snapshot_sqlite,
)
from src.db.models import (  # noqa: E402
    Base,
    IngestJob,
    KGEntityRecord,
    KGRelationRecord,
    StoredDocumentBlob,
)
from src.document_files import DocumentFileError, find_original_document  # noqa: E402
from src.vector_store_pgvector import (  # noqa: E402
    _lexical_document,
    _normalize_dsn,
    _safe_metadata,
    _vector_literal,
)


TERMINAL_JOB_STATUSES = frozenset({"done", "failed", "interrupted"})
SHARED_TABLES = frozenset(
    {
        "rag_chunks",
        "rag_collection_revisions",
        "stored_document_blobs",
        "kg_entities",
        "kg_relations",
    }
)
TRANSIENT_TABLES = frozenset({"ingest_worker_heartbeats"})
BASE_TABLES = frozenset(table.name for table in Base.metadata.sorted_tables)
REQUIRED_TARGET_TABLES = BASE_TABLES | SHARED_TABLES
WRITABLE_TARGET_TABLES = REQUIRED_TARGET_TABLES - TRANSIENT_TABLES
RELATIONAL_TABLES = BASE_TABLES - SHARED_TABLES - TRANSIENT_TABLES
_BATCH_SIZE = 500
_CHROMA_MAX_ID = 128
_CHROMA_MAX_COLLECTION = 255
_CHROMA_MAX_SOURCE = 1024


class MigrationError(RuntimeError):
    """A fail-closed migration problem that can be shown to the operator."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _safe_remove_tree(path: Path, parent: Path) -> None:
    """Remove only a failed snapshot directory created directly under parent."""
    resolved = path.resolve()
    parent_resolved = parent.resolve()
    if resolved.parent != parent_resolved:
        raise MigrationError(f"拒绝清理快照目录之外的路径: {resolved}")
    shutil.rmtree(resolved, ignore_errors=True)


def _tree_digest(root: Path) -> Dict[str, Any]:
    """Hash a directory tree without following links out of the source."""
    digest = hashlib.sha256()
    file_count = 0
    size_bytes = 0
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise MigrationError(f"源目录包含符号链接，拒绝迁移: {path}")
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        size = path.stat().st_size
        digest.update(relative.encode("utf-8"))
        digest.update(b"\x00")
        digest.update(str(size).encode("ascii"))
        digest.update(b"\x00")
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        file_count += 1
        size_bytes += size
    return {
        "sha256": digest.hexdigest(),
        "files": file_count,
        "bytes": size_bytes,
    }


def _file_stat(path: Path) -> Optional[Tuple[int, int]]:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return (int(stat.st_size), int(stat.st_mtime_ns))


def _tree_stat_state(root: Path) -> Optional[List[Tuple[str, int, int]]]:
    """Capture a cheap before/after change detector for an offline source."""
    if not root.exists():
        return None
    state: List[Tuple[str, int, int]] = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        stat = path.stat()
        state.append(
            (
                path.relative_to(root).as_posix(),
                int(stat.st_size),
                int(stat.st_mtime_ns),
            )
        )
    return state


def _sqlite_source_state(path: Path) -> List[Tuple[str, Optional[Tuple[int, int]]]]:
    # The shared-memory index can change on reads, while the database and WAL
    # content only change when a writer commits (or starts a transaction).
    candidates = [
        path,
        Path(str(path) + "-wal"),
        Path(str(path) + "-journal"),
    ]
    state: List[Tuple[str, Optional[Tuple[int, int]]]] = []
    for index, candidate in enumerate(candidates):
        info = _file_stat(candidate)
        # SQLite may create an empty -wal/-journal sidecar merely by opening a
        # WAL-mode database read-only.  A zero-byte sidecar contains no change.
        if index and info is not None and info[0] == 0:
            info = None
        state.append((str(candidate), info))
    return state


def _assert_source_unchanged(
    label: str,
    before: Any,
    after: Any,
) -> None:
    if before != after:
        raise MigrationError(
            f"{label} 在迁移期间发生变化；事务已回滚。请在维护窗口停止全部 API/worker 后重试"
        )


def _snapshot_chroma(
    chroma_dir: Path,
    snapshot_dir: Path,
    stamp: str,
) -> Dict[str, Any]:
    if not chroma_dir.exists():
        return {
            "source": str(chroma_dir),
            "snapshot": None,
            "exists": False,
            "tree_sha256": None,
            "files": 0,
            "bytes": 0,
        }
    if not chroma_dir.is_dir():
        raise MigrationError(f"Chroma 路径不是目录: {chroma_dir}")
    target = snapshot_dir / f"chroma-before-postgres-{stamp}"
    if target.resolve().is_relative_to(chroma_dir.resolve()):
        raise MigrationError("快照目录不能位于 Chroma 源目录内部")
    before = _tree_digest(chroma_dir)
    try:
        shutil.copytree(chroma_dir, target, symlinks=False)
        copied = _tree_digest(target)
    except Exception:
        if target.exists():
            _safe_remove_tree(target, snapshot_dir)
        raise
    if copied != before:
        _safe_remove_tree(target, snapshot_dir)
        raise MigrationError(
            "Chroma 目录在复制期间发生变化；请停止全部 API/worker 后重新执行维护窗口迁移"
        )
    return {
        "source": str(chroma_dir),
        "snapshot": str(target),
        "exists": True,
        **copied,
    }


def _snapshot_jobs_file(
    jobs_file: Path,
    snapshot_dir: Path,
    stamp: str,
) -> Tuple[Optional[Path], Optional[str]]:
    if not jobs_file.exists():
        return None, None
    if not jobs_file.is_file():
        raise MigrationError(f"任务状态路径不是文件: {jobs_file}")
    source_digest = _sha256_file(jobs_file)
    target = snapshot_dir / f"ingest-jobs-before-postgres-{stamp}.json"
    shutil.copy2(jobs_file, target)
    copied_digest = _sha256_file(target)
    if copied_digest != source_digest:
        target.unlink(missing_ok=True)
        raise MigrationError("任务状态文件在复制期间发生变化；请先停止全部 API/worker")
    return target, copied_digest


def _read_json_jobs(path: Optional[Path]) -> Dict[str, Dict[str, Any]]:
    if path is None:
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise MigrationError(f"无法解析任务状态快照: {exc}") from exc
    if not isinstance(payload, dict):
        raise MigrationError("任务状态快照必须是 job_id -> job 的 JSON 对象")
    jobs: Dict[str, Dict[str, Any]] = {}
    for job_id, raw in payload.items():
        if not isinstance(raw, dict):
            raise MigrationError(f"任务 {job_id!r} 状态不是对象")
        job = dict(raw)
        job["job_id"] = str(job.get("job_id") or job_id)
        status = str(job.get("status") or "").strip().lower()
        if status not in TERMINAL_JOB_STATUSES:
            raise MigrationError(
                f"存在未完成的 Json 入库任务 {job['job_id']}（status={status or 'missing'}）；"
                "请先等待任务结束并在维护窗口重新执行"
            )
        job["status"] = status
        jobs[job["job_id"]] = job
    return jobs


def _source_metadata(source_engine: Engine) -> MetaData:
    source_meta = MetaData()
    try:
        source_meta.reflect(bind=source_engine)
    except Exception as exc:  # noqa: BLE001
        raise MigrationError(f"无法读取 SQLite 快照结构: {exc}") from exc
    return source_meta


def _validate_source_jobs(source_connection: Connection, source_meta: MetaData) -> int:
    """Reject active jobs in the optional SQL job table and return terminal count."""
    table = source_meta.tables.get("ingest_jobs")
    if table is None:
        return 0
    rows = source_connection.execute(
        select(table.c.id, table.c.status)
    ).mappings()
    terminal = 0
    for row in rows:
        status = str(row.get("status") or "").strip().lower()
        if status not in TERMINAL_JOB_STATUSES:
            raise MigrationError(
                f"存在未完成的 SQL 入库任务 {row.get('id')}（status={status or 'missing'}）；"
                "请先排空队列并停止全部 worker"
            )
        terminal += 1
    return terminal


def _discover_graph_sources(
    kg_dir: Path,
    snapshot_dir: Path,
    stamp: str,
    default_tenant: str,
) -> List[Dict[str, Any]]:
    if not kg_dir.exists():
        return []
    if not kg_dir.is_dir():
        raise MigrationError(f"图谱目录不是目录: {kg_dir}")
    candidates = sorted(kg_dir.glob("kg_*.db"))
    global_graph = kg_dir / "kg.db"
    if global_graph.exists():
        candidates.insert(0, global_graph)
    sources: List[Dict[str, Any]] = []
    seen_tenants: set[str] = set()
    for index, path in enumerate(candidates, start=1):
        if not path.is_file():
            continue
        if path.name == "kg.db":
            tenant_id = str(default_tenant or "default")
        else:
            tenant_id = path.stem[3:]
        if not tenant_id:
            raise MigrationError(f"无法从图谱文件名确定租户: {path.name}")
        if tenant_id in seen_tenants:
            raise MigrationError(f"同一租户存在多个本地图谱文件: {tenant_id}")
        seen_tenants.add(tenant_id)
        target = snapshot_dir / f"kg-{index:04d}-{stamp}.db"
        watch_state = _sqlite_source_state(path)
        try:
            digest = snapshot_sqlite(path, target)
        except Exception as exc:  # noqa: BLE001
            raise MigrationError(f"无法快照本地图谱 {path.name}: {exc}") from exc
        sources.append(
            {
                "tenant_id": tenant_id,
                "source": str(path),
                "snapshot": str(target),
                "snapshot_sha256": digest,
                "_watch_state": watch_state,
            }
        )
    return sources


def _normalize_json_column(
    value: Any,
    *,
    expected: type,
    fallback: str,
    location: str,
) -> str:
    if isinstance(value, expected):
        parsed = value
    else:
        raw = value if value not in (None, "") else fallback
        try:
            parsed = json.loads(str(raw))
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise MigrationError(f"{location} 不是合法 JSON: {exc}") from exc
    if not isinstance(parsed, expected):
        raise MigrationError(f"{location} JSON 类型不符合预期")
    return json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))


def _validate_text_length(value: str, limit: int, location: str) -> str:
    if "\x00" in value:
        raise MigrationError(f"{location} 包含 PostgreSQL 不支持的 NUL 字符")
    if len(value) > limit:
        raise MigrationError(
            f"{location} 长度为 {len(value)}，超过目标列上限 {limit}"
        )
    return value


def _insert_rows(
    connection: Connection,
    table: Any,
    rows: Iterable[Dict[str, Any]],
    *,
    label: str,
    batch_size: int = _BATCH_SIZE,
) -> int:
    batch: List[Dict[str, Any]] = []
    count = 0
    for row in rows:
        batch.append(row)
        count += 1
        if len(batch) >= batch_size:
            _execute_batch(connection, table, batch, label)
            batch.clear()
    if batch:
        _execute_batch(connection, table, batch, label)
    return count


def _execute_batch(
    connection: Connection,
    table: Any,
    batch: Sequence[Dict[str, Any]],
    label: str,
) -> None:
    try:
        connection.execute(table.insert(), list(batch))
    except IntegrityError as exc:
        raise MigrationError(
            f"迁移 {label} 时发生主键/唯一键冲突；目标库可能已有数据，未写入任何变更"
        ) from exc


def _copy_relational_tables(
    source_connection: Connection,
    source_meta: MetaData,
    target: Connection,
) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for table in Base.metadata.sorted_tables:
        if table.name not in RELATIONAL_TABLES:
            continue
        source_table = source_meta.tables.get(table.name)
        if source_table is None:
            continue
        source_columns = {column.name for column in source_table.columns}
        columns = [column for column in table.columns if column.name in source_columns]
        if not columns:
            continue

        def converted_rows() -> Iterable[Dict[str, Any]]:
            selected = [source_table.c[column.name] for column in columns]
            result = source_connection.execute(select(*selected)).mappings()
            for row in result:
                yield {
                    column.name: convert_value(row[column.name], column)
                    for column in columns
                }

        counts[table.name] = _insert_rows(
            target,
            table,
            converted_rows(),
            label=f"表 {table.name}",
        )
    return counts


def _import_json_jobs(
    target: Connection,
    jobs: Dict[str, Dict[str, Any]],
) -> Tuple[int, int]:
    if not jobs:
        return 0, 0
    existing = {
        str(row[0])
        for row in target.execute(text("SELECT id FROM ingest_jobs")).all()
    }
    rows: List[Dict[str, Any]] = []
    duplicates = 0
    now = time.time()
    for job_id, job in sorted(jobs.items()):
        if job_id in existing:
            duplicates += 1
            continue
        meta = job.get("meta") if isinstance(job.get("meta"), dict) else {}
        result = job.get("result")
        try:
            created_at = float(job.get("created_at") or now)
            updated_at = float(job.get("updated_at") or created_at)
            progress = max(0.0, min(1.0, float(job.get("progress") or 0.0)))
        except (TypeError, ValueError) as exc:
            raise MigrationError(f"任务 {job_id} 的时间或进度字段不合法") from exc
        rows.append(
            {
                "id": str(job_id),
                "kind": str(job.get("kind") or "unknown")[:32],
                "label": str(job.get("label") or "")[:512],
                "status": str(job.get("status") or ""),
                "stage": str(job.get("stage") or "")[:64],
                "progress": progress,
                "owner": (str(job["owner"])[:128] if job.get("owner") else None),
                "meta_json": _json_dump(meta),
                "result_json": None if result is None else _json_dump(result),
                "error": str(job.get("error")) if job.get("error") is not None else None,
                "created_at": created_at,
                "updated_at": updated_at,
            }
        )
    inserted = _insert_rows(
        target,
        IngestJob.__table__,
        rows,
        label="终态 JSON 任务历史",
    )
    return inserted, duplicates


def _open_chroma_collections(snapshot: Path) -> List[Any]:
    try:
        import chromadb
        from chromadb.config import Settings
    except ImportError as exc:  # pragma: no cover - core install includes it
        raise MigrationError("迁移 Chroma 需要安装 chromadb") from exc
    try:
        client = chromadb.PersistentClient(
            path=str(snapshot),
            settings=Settings(anonymized_telemetry=False),
        )
        raw = list(client.list_collections())
        collections: List[Any] = []
        for item in raw:
            name = str(getattr(item, "name", "") or item)
            collection = item if hasattr(item, "get") else client.get_collection(name)
            collections.append(collection)
        return sorted(collections, key=lambda item: str(item.name))
    except MigrationError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise MigrationError(f"无法打开 Chroma 快照: {exc}") from exc


def _insert_rag_chunk_batch(
    connection: Connection,
    rows: Sequence[Dict[str, Any]],
    *,
    is_postgres: bool,
    collection_name: str,
) -> None:
    if not rows:
        return
    if is_postgres:
        statement = text(
            """
            INSERT INTO rag_chunks
                (collection_name, id, source, chunk_index, text, metadata,
                 embedding, embedding_dim, lexical_text)
            VALUES
                (:collection_name, :id, :source, :chunk_index, :text,
                 CAST(:metadata AS jsonb), CAST(:embedding AS vector),
                 :embedding_dim, :lexical_text)
            """
        )
    else:
        statement = text(
            """
            INSERT INTO rag_chunks
                (collection_name, id, source, chunk_index, text, metadata,
                 embedding_json, embedding_dim, lexical_text)
            VALUES
                (:collection_name, :id, :source, :chunk_index, :text, :metadata,
                 :embedding, :embedding_dim, :lexical_text)
            """
        )
    try:
        connection.execute(statement, list(rows))
    except IntegrityError as exc:
        raise MigrationError(
            f"迁移 collection {collection_name} 时发生主键冲突；目标库可能已有相同 chunk id"
        ) from exc


def _migrate_chroma(
    target: Connection,
    snapshot_info: Dict[str, Any],
    *,
    batch_size: int,
    is_postgres: bool,
) -> Dict[str, Any]:
    snapshot = snapshot_info.get("snapshot")
    if not snapshot:
        return {"collections": [], "chunks": 0, "dimensions": []}
    collections = _open_chroma_collections(Path(snapshot))
    report: List[Dict[str, Any]] = []
    dimensions: set[int] = set()
    total_chunks = 0
    step = max(1, int(batch_size or 512))

    for collection in collections:
        name = str(collection.name)
        _validate_text_length(name, _CHROMA_MAX_COLLECTION, "Chroma collection 名")
        try:
            expected = int(collection.count())
        except Exception as exc:  # noqa: BLE001
            raise MigrationError(f"读取 collection {name} 行数失败: {exc}") from exc

        offset = 0
        imported = 0
        dimension: Optional[int] = None
        seen_ids: set[str] = set()
        while offset < expected:
            try:
                page = collection.get(
                    limit=step,
                    offset=offset,
                    include=["documents", "metadatas", "embeddings"],
                )
            except Exception as exc:  # noqa: BLE001
                raise MigrationError(
                    f"读取 collection {name} 的 offset={offset} 批次失败: {exc}"
                ) from exc
            ids = page.get("ids") or []
            if not ids:
                break
            documents = page.get("documents") or []
            metadatas = page.get("metadatas") or []
            embeddings = page.get("embeddings")
            if embeddings is None:
                raise MigrationError(f"collection {name} 未返回向量数据，拒绝丢失向量")
            embeddings = list(embeddings)
            if not (len(ids) == len(documents) == len(metadatas) == len(embeddings)):
                raise MigrationError(f"collection {name} 返回的分块字段数量不一致")

            rows: List[Dict[str, Any]] = []
            for raw_id, raw_document, raw_metadata, raw_embedding in zip(
                ids, documents, metadatas, embeddings
            ):
                chunk_id = _validate_text_length(
                    str(raw_id), _CHROMA_MAX_ID, f"collection {name} 的 chunk id"
                )
                if chunk_id in seen_ids:
                    raise MigrationError(f"collection {name} 返回重复 chunk id: {chunk_id}")
                seen_ids.add(chunk_id)
                text_value = str(raw_document or "")
                if "\x00" in text_value:
                    raise MigrationError(
                        f"collection {name} 的 chunk {chunk_id} 文本包含 NUL 字符"
                    )
                metadata = _safe_metadata(dict(raw_metadata or {}))
                raw_source = metadata.get("source") or metadata.get("filepath") or "unknown"
                source = _validate_text_length(
                    str(raw_source),
                    _CHROMA_MAX_SOURCE,
                    f"collection {name} 的 chunk {chunk_id} source",
                )
                try:
                    chunk_index = int(metadata.get("chunk_index", 0) or 0)
                except (TypeError, ValueError) as exc:
                    raise MigrationError(
                        f"collection {name} 的 chunk {chunk_id} chunk_index 不合法"
                    ) from exc
                metadata.setdefault("chunk_index", chunk_index)
                try:
                    vector = [float(value) for value in raw_embedding]
                    if not vector:
                        raise ValueError("空向量")
                    vector_literal = _vector_literal(vector)
                except (TypeError, ValueError) as exc:
                    raise MigrationError(
                        f"collection {name} 的 chunk {chunk_id} 向量不合法: {exc}"
                    ) from exc
                if dimension is None:
                    dimension = len(vector)
                    dimensions.add(dimension)
                elif len(vector) != dimension:
                    raise MigrationError(
                        f"collection {name} 混入不同向量维度: {len(vector)} != {dimension}"
                    )
                rows.append(
                    {
                        "collection_name": name,
                        "id": chunk_id,
                        "source": source,
                        "chunk_index": chunk_index,
                        "text": text_value,
                        "metadata": _json_dump(metadata),
                        "embedding": vector_literal if is_postgres else _json_dump(vector),
                        "embedding_dim": len(vector),
                        "lexical_text": _lexical_document(text_value),
                    }
                )
            _insert_rag_chunk_batch(
                target,
                rows,
                is_postgres=is_postgres,
                collection_name=name,
            )
            imported += len(ids)
            offset += len(ids)

        if imported != expected:
            raise MigrationError(
                f"collection {name} 搬运数量不一致: source={expected}, imported={imported}"
            )
        target.execute(
            text(
                "INSERT INTO rag_collection_revisions "
                "(collection_name, revision) VALUES (:name, :revision)"
            ),
            {"name": name, "revision": 1 if imported else 0},
        )
        total_chunks += imported
        report.append(
            {
                "name": name,
                "chunks": imported,
                "dimension": dimension,
            }
        )
    return {
        "collections": report,
        "chunks": total_chunks,
        "dimensions": sorted(dimensions),
    }


def _migrate_raw_documents(
    target: Connection,
    source_connection: Connection,
    source_meta: MetaData,
    raw_dir: Path,
    *,
    strict: bool,
) -> Dict[str, Any]:
    documents = source_meta.tables.get("document_records")
    if documents is None:
        return {"blobs": 0, "bytes": 0, "skipped": [], "files": []}

    defaults: Dict[str, str] = {}
    knowledge_bases = source_meta.tables.get("knowledge_bases")
    if knowledge_bases is not None:
        for row in source_connection.execute(
            select(
                knowledge_bases.c.user_id,
                knowledge_bases.c.id,
                knowledge_bases.c.is_default,
            )
        ).mappings():
            if bool(row.get("is_default")) and row.get("user_id") not in defaults:
                defaults[str(row["user_id"])] = str(row["id"])

    blob_table = StoredDocumentBlob.__table__
    skipped: List[Dict[str, Any]] = []
    files: List[Tuple[Path, str]] = []
    seen_locations: set[Tuple[str, str, str]] = set()
    existing_active = {
        (str(row[0]), str(row[1]), str(row[2]))
        for row in target.execute(
            text(
                "SELECT user_id, kb_id, source FROM stored_document_blobs "
                "WHERE status = 'active'"
            )
        ).all()
    }
    imported = 0
    total_bytes = 0

    rows = source_connection.execute(select(documents)).mappings()
    for row in rows:
        user_id = str(row.get("user_id") or "")
        kb_id = str(row.get("kb_id") or defaults.get(user_id) or "")
        source = str(row.get("source") or "")
        reason = ""
        path: Optional[Path] = None
        if not kb_id:
            reason = "missing_default_kb"
        elif "://" in source:
            reason = "remote_url"
        else:
            try:
                path = find_original_document(raw_dir, user_id, source)
            except DocumentFileError:
                reason = "invalid_source"
            else:
                if path is None:
                    reason = "missing_raw_file"
        if reason:
            skipped.append({**row, "reason": reason})
            if strict and reason != "remote_url":
                raise MigrationError(
                    f"严格模式拒绝跳过原文文档 {source!r}（user={user_id}, reason={reason}）"
                )
            continue
        assert path is not None
        location = (user_id, kb_id, source)
        if location in seen_locations or location in existing_active:
            raise MigrationError(
                f"同一原文位置存在多条活动文档记录: user={user_id}, kb={kb_id}, source={source!r}"
            )
        seen_locations.add(location)
        try:
            content = path.read_bytes()
        except OSError as exc:
            raise MigrationError(f"读取原文失败 {path}: {exc}") from exc
        digest = hashlib.sha256(content).hexdigest()
        created_at = convert_value(row.get("created_at"), blob_table.c.created_at)
        updated_at = convert_value(row.get("updated_at"), blob_table.c.updated_at)
        now = _utc_now()
        values = {
            "id": str(uuid.uuid4()),
            "user_id": user_id,
            "kb_id": kb_id,
            "source": source,
            "original_name": Path(source).name or source,
            "content_type": (
                mimetypes.guess_type(source)[0] or "application/octet-stream"
            ),
            "sha256": digest,
            "size_bytes": len(content),
            "content": content,
            "status": "active",
            "document_id": str(row.get("id") or "") or None,
            "created_at": created_at or now,
            "updated_at": updated_at or created_at or now,
        }
        try:
            target.execute(blob_table.insert(), values)
        except IntegrityError as exc:
            raise MigrationError(f"写入原文 blob 失败: {source!r}") from exc
        imported += 1
        total_bytes += len(content)
        files.append((path, digest))

    return {
        "blobs": imported,
        "bytes": total_bytes,
        "skipped": skipped,
        "files": files,
    }


def _verify_raw_files_unchanged(files: Sequence[Tuple[Path, str]]) -> None:
    for path, expected in files:
        try:
            actual = _sha256_file(path)
        except OSError as exc:
            raise MigrationError(
                f"原文在迁移期间被移动或删除，事务已回滚: {path}"
            ) from exc
        if actual != expected:
            raise MigrationError(
                f"原文在迁移期间发生变化，事务已回滚: {path}"
            )


def _read_sqlite_rows(
    snapshot: Path,
    table: str,
) -> List[Dict[str, Any]]:
    uri = snapshot.resolve().as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    try:
        quick = connection.execute("PRAGMA quick_check").fetchone()
        if not quick or str(quick[0]).lower() != "ok":
            raise MigrationError(f"图谱 SQLite 快照完整性检查失败: {snapshot}")
        exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if not exists:
            return []
        columns = {
            str(item[1]) for item in connection.execute(f"PRAGMA table_info({table})")
        }
        if table == "entities":
            wanted = [
                "name",
                "type",
                "description",
                "aliases",
                "attributes",
                "created_at",
            ]
        else:
            wanted = [
                "source",
                "target",
                "type",
                "description",
                "weight",
                "attributes",
                "source_doc",
                "confidence",
                "chunk_id",
                "created_at",
            ]
        selected = ", ".join(f'"{name}"' for name in wanted if name in columns)
        return [dict(row) for row in connection.execute(f"SELECT {selected} FROM {table}")]
    except MigrationError:
        raise
    except sqlite3.Error as exc:
        raise MigrationError(f"读取图谱快照 {snapshot} 失败: {exc}") from exc
    finally:
        connection.close()


def _migrate_graph_sources(
    target: Connection,
    sources: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    entity_table = KGEntityRecord.__table__
    relation_table = KGRelationRecord.__table__
    report: List[Dict[str, Any]] = []
    for source in sources:
        tenant_id = _validate_text_length(
            str(source["tenant_id"]), 64, "知识图谱 tenant_id"
        )
        snapshot = Path(source["snapshot"])
        raw_entities = _read_sqlite_rows(snapshot, "entities")
        raw_relations = _read_sqlite_rows(snapshot, "relations")
        known_names: set[str] = set()
        entity_rows: List[Dict[str, Any]] = []
        now = _utc_now()
        for row in raw_entities:
            name = _validate_text_length(
                str(row.get("name") or ""), 512, f"{tenant_id} 实体名"
            )
            created = convert_value(row.get("created_at"), entity_table.c.created_at)
            created = created or now
            location = f"{tenant_id} 实体 {name!r}"
            entity_rows.append(
                {
                    "tenant_id": tenant_id,
                    "name": name,
                    "entity_type": _validate_text_length(
                        str(row.get("type") or "Other"), 64, f"{location} 类型"
                    ),
                    "description": str(row.get("description") or ""),
                    "aliases_json": _normalize_json_column(
                        row.get("aliases"),
                        expected=list,
                        fallback="[]",
                        location=f"{location} aliases",
                    ),
                    "attributes_json": _normalize_json_column(
                        row.get("attributes"),
                        expected=dict,
                        fallback="{}",
                        location=f"{location} attributes",
                    ),
                    "created_at": created,
                    "updated_at": created,
                }
            )
            known_names.add(name)
        _insert_rows(
            target,
            entity_table,
            entity_rows,
            label=f"租户 {tenant_id} 图谱实体",
        )

        synthesized: Dict[str, Dict[str, Any]] = {}
        relation_rows: List[Dict[str, Any]] = []
        for row in raw_relations:
            source_name = _validate_text_length(
                str(row.get("source") or ""), 512, f"{tenant_id} 关系 source"
            )
            target_name = _validate_text_length(
                str(row.get("target") or ""), 512, f"{tenant_id} 关系 target"
            )
            if not source_name or not target_name:
                raise MigrationError(f"租户 {tenant_id} 图谱存在缺少端点的关系")
            relation_type = _validate_text_length(
                str(row.get("type") or ""), 128, f"{tenant_id} 关系类型"
            )
            created = convert_value(row.get("created_at"), relation_table.c.created_at)
            created = created or now
            for endpoint in (source_name, target_name):
                if endpoint not in known_names and endpoint not in synthesized:
                    synthesized[endpoint] = {
                        "tenant_id": tenant_id,
                        "name": endpoint,
                        "entity_type": "Other",
                        "description": "",
                        "aliases_json": "[]",
                        "attributes_json": "{}",
                        "created_at": created,
                        "updated_at": created,
                    }
            try:
                weight = float(row.get("weight") if row.get("weight") is not None else 1.0)
                confidence = float(
                    row.get("confidence")
                    if row.get("confidence") is not None
                    else 1.0
                )
                if not math.isfinite(weight) or not math.isfinite(confidence):
                    raise ValueError("权重包含 NaN 或无穷值")
            except (TypeError, ValueError) as exc:
                raise MigrationError(
                    f"租户 {tenant_id} 图谱关系 {source_name}->{target_name} 权重不合法"
                ) from exc
            source_doc = _validate_text_length(
                str(row.get("source_doc") or ""),
                1024,
                f"租户 {tenant_id} 图谱关系 source_doc",
            )
            chunk_id = (
                _validate_text_length(
                    str(row.get("chunk_id")),
                    128,
                    f"租户 {tenant_id} 图谱关系 chunk_id",
                )
                if row.get("chunk_id") is not None
                else None
            )
            attributes_text = _normalize_json_column(
                row.get("attributes"),
                expected=dict,
                fallback="{}",
                location=f"{tenant_id} 关系 attributes",
            )
            attributes = json.loads(attributes_text)
            for key in ("source_doc", "confidence", "chunk_id"):
                attributes.pop(key, None)
            relation_rows.append(
                {
                    "tenant_id": tenant_id,
                    "source_name": source_name,
                    "target_name": target_name,
                    "relation_type": relation_type,
                    "description": str(row.get("description") or ""),
                    "weight": weight,
                    "attributes_json": _json_dump(attributes),
                    "source_doc": source_doc,
                    "confidence": confidence,
                    "chunk_id": chunk_id,
                    "created_at": created,
                    "updated_at": created,
                }
            )
        if synthesized:
            _insert_rows(
                target,
                entity_table,
                synthesized.values(),
                label=f"租户 {tenant_id} 图谱补全端点实体",
            )
        _insert_rows(
            target,
            relation_table,
            relation_rows,
            label=f"租户 {tenant_id} 图谱关系",
        )
        report.append(
            {
                "tenant_id": tenant_id,
                "source": source["source"],
                "snapshot": source["snapshot"],
                "source_sha256": source["snapshot_sha256"],
                "entities_source": len(entity_rows),
                "entities_synthesized": len(synthesized),
                "entities_total": len(entity_rows) + len(synthesized),
                "relations": len(relation_rows),
            }
        )
    return report


def _table_counts(connection: Connection) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for name in sorted(REQUIRED_TARGET_TABLES):
        counts[name] = int(
            connection.execute(text(f'SELECT COUNT(*) FROM "{name}"')).scalar_one()
        )
    return counts


def _lock_target_tables(connection: Connection) -> None:
    if connection.dialect.name != "postgresql":
        return
    names = ", ".join(f'"{name}"' for name in sorted(REQUIRED_TARGET_TABLES))
    connection.exec_driver_sql(f"LOCK TABLE {names} IN EXCLUSIVE MODE")


def _validate_target(
    target_engine: Engine,
    *,
    allow_sqlite_compat: bool,
) -> Dict[str, Any]:
    dialect = target_engine.dialect.name
    if dialect == "postgresql":
        pass
    elif dialect == "sqlite" and allow_sqlite_compat:
        pass
    else:
        raise MigrationError("共享存储迁移的目标必须是 PostgreSQL")
    inspector = inspect(target_engine)
    tables = set(inspector.get_table_names())
    missing = sorted(REQUIRED_TARGET_TABLES - tables)
    if missing:
        raise MigrationError(
            "目标库缺少共享存储表（请先执行 alembic upgrade head）: "
            + ", ".join(missing)
        )
    revision = None
    if dialect == "postgresql":
        if "alembic_version" not in tables:
            raise MigrationError("目标库没有 alembic_version；请先执行 alembic upgrade head")
        with target_engine.connect() as connection:
            revisions = [
                str(value)
                for value in connection.execute(
                    text("SELECT version_num FROM alembic_version")
                ).scalars()
            ]
        if not revisions:
            raise MigrationError("目标库尚未执行 Alembic 迁移")
        revision = revisions[0] if len(revisions) == 1 else sorted(revisions)
    return {"dialect": dialect, "alembic_revision": revision}


def _write_manifest(
    snapshot_dir: Path,
    stamp: str,
    report: Dict[str, Any],
) -> Path:
    manifest = snapshot_dir / f"migration-to-shared-postgres-{stamp}.json"
    temporary = manifest.with_name(manifest.name + ".tmp")
    temporary.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    os.replace(temporary, manifest)
    return manifest


def migrate_to_shared_postgres(
    *,
    sqlite_path: Path,
    snapshot_dir: Path,
    database_url: str = "",
    chroma_dir: Optional[Path] = None,
    raw_dir: Optional[Path] = None,
    kg_dir: Optional[Path] = None,
    jobs_file: Optional[Path] = None,
    allow_nonempty: bool = False,
    strict: bool = False,
    chroma_batch_size: int = 512,
    kg_default_tenant: str = "default",
    target_engine: Optional[Engine] = None,
    allow_sqlite_compat: bool = False,
) -> Dict[str, Any]:
    sqlite_path = Path(sqlite_path).resolve()
    snapshot_dir = Path(snapshot_dir).resolve()
    chroma_dir = Path(chroma_dir or sqlite_path.parent / "chroma_db").resolve()
    raw_dir = Path(raw_dir or sqlite_path.parent / "raw").resolve()
    kg_dir = Path(kg_dir or sqlite_path.parent).resolve()
    jobs_file = Path(jobs_file or sqlite_path.parent / "ingest_jobs.json").resolve()

    if not sqlite_path.is_file():
        raise FileNotFoundError(sqlite_path)
    if snapshot_dir.resolve().is_relative_to(chroma_dir.resolve()) and chroma_dir.exists():
        raise MigrationError("snapshot-dir 不能位于 Chroma 源目录内部")

    owned_engine = target_engine is None
    if target_engine is None:
        if not str(database_url or "").startswith("postgres"):
            raise MigrationError("目标 DATABASE_URL 必须是 PostgreSQL")
        try:
            target_engine = create_engine(
                _normalize_dsn(database_url), pool_pre_ping=True
            )
        except Exception as exc:  # noqa: BLE001
            raise MigrationError(f"无法创建 PostgreSQL 引擎: {exc}") from exc
    assert target_engine is not None
    target_schema = _validate_target(
        target_engine, allow_sqlite_compat=allow_sqlite_compat
    )
    is_postgres = target_engine.dialect.name == "postgresql"

    started_at = _utc_iso()
    started = time.monotonic()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    snapshot_dir.mkdir(parents=True, exist_ok=True, mode=0o700)

    source_engine = None
    try:
        sqlite_watch = _sqlite_source_state(sqlite_path)
        jobs_watch = _file_stat(jobs_file)
        chroma_watch = _tree_stat_state(chroma_dir)
        sqlite_snapshot = snapshot_dir / f"sqlite-before-postgres-{stamp}.db"
        sqlite_digest = snapshot_sqlite(sqlite_path, sqlite_snapshot)
        jobs_snapshot, jobs_digest = _snapshot_jobs_file(
            jobs_file, snapshot_dir, stamp
        )
        json_jobs = _read_json_jobs(jobs_snapshot)

        source_engine = create_engine(f"sqlite:///{sqlite_snapshot}")
        source_meta = _source_metadata(source_engine)
        with source_engine.connect() as source_connection:
            sql_terminal_jobs = _validate_source_jobs(
                source_connection, source_meta
            )

        graph_sources = _discover_graph_sources(
            kg_dir,
            snapshot_dir,
            stamp,
            kg_default_tenant,
        )
        chroma_snapshot = _snapshot_chroma(chroma_dir, snapshot_dir, stamp)

        nonempty_before: Dict[str, int] = {}
        with target_engine.begin() as target:
            _lock_target_tables(target)
            before = _table_counts(target)
            nonempty_before = {
                name: count
                for name, count in before.items()
                if count and name in WRITABLE_TARGET_TABLES
            }
            if nonempty_before and not allow_nonempty:
                details = ", ".join(
                    f"{name}={count}" for name, count in sorted(nonempty_before.items())
                )
                raise MigrationError(
                    f"目标表已有数据，拒绝初始切换迁移（{details}）；"
                    "请使用空库，或明确传入 --allow-nonempty 合并互不冲突的数据"
                )

            delta: Dict[str, int] = defaultdict(int)
            with source_engine.connect() as source_connection:
                relational_counts = _copy_relational_tables(
                    source_connection, source_meta, target
                )
                for name, count in relational_counts.items():
                    delta[name] += count
                json_inserted, json_duplicates = _import_json_jobs(target, json_jobs)
                delta["ingest_jobs"] += json_inserted

                chroma_report = _migrate_chroma(
                    target,
                    chroma_snapshot,
                    batch_size=chroma_batch_size,
                    is_postgres=is_postgres,
                )
                delta["rag_chunks"] += int(chroma_report["chunks"])
                delta["rag_collection_revisions"] += len(chroma_report["collections"])

                raw_report = _migrate_raw_documents(
                    target,
                    source_connection,
                    source_meta,
                    raw_dir,
                    strict=strict,
                )
                delta["stored_document_blobs"] += int(raw_report["blobs"])

                graph_report = _migrate_graph_sources(target, graph_sources)
                delta["kg_entities"] += sum(
                    int(item["entities_total"]) for item in graph_report
                )
                delta["kg_relations"] += sum(
                    int(item["relations"]) for item in graph_report
                )

                if strict:
                    knowledge_bases = source_meta.tables.get("knowledge_bases")
                    if knowledge_bases is not None:
                        imported_collections = {
                            item["name"] for item in chroma_report["collections"]
                        }
                        for row in source_connection.execute(
                            select(
                                knowledge_bases.c.id,
                                knowledge_bases.c.collection_name,
                                knowledge_bases.c.chunk_count,
                            )
                        ).mappings():
                            if int(row.get("chunk_count") or 0) <= 0:
                                continue
                            collection_name = str(row.get("collection_name") or "")
                            if collection_name not in imported_collections:
                                raise MigrationError(
                                    f"严格模式发现知识库 {row.get('id')} 声明有分块，"
                                    f"但 Chroma 快照中缺少 collection {collection_name!r}"
                                )

                _verify_raw_files_unchanged(raw_report["files"])
                _assert_source_unchanged(
                    "业务 SQLite",
                    sqlite_watch,
                    _sqlite_source_state(sqlite_path),
                )
                _assert_source_unchanged(
                    "任务状态 JSON",
                    jobs_watch,
                    _file_stat(jobs_file),
                )
                if jobs_snapshot is not None:
                    if _sha256_file(jobs_file) != jobs_digest:
                        raise MigrationError(
                            "任务状态 JSON 在迁移期间发生变化；事务已回滚"
                        )
                _assert_source_unchanged(
                    "Chroma 持久化目录",
                    chroma_watch,
                    _tree_stat_state(chroma_dir),
                )
                for graph_source in graph_sources:
                    _assert_source_unchanged(
                        f"本地图谱 {graph_source['tenant_id']}",
                        graph_source["_watch_state"],
                        _sqlite_source_state(Path(graph_source["source"])),
                    )

            after = _table_counts(target)
            mismatches: List[str] = []
            for name in sorted(WRITABLE_TARGET_TABLES):
                expected = int(before.get(name, 0)) + int(delta.get(name, 0))
                if int(after.get(name, 0)) != expected:
                    mismatches.append(
                        f"{name}: expected={expected}, actual={after.get(name, 0)}"
                    )
            if mismatches:
                raise MigrationError(
                    "PostgreSQL 事务内行数校验失败: " + "; ".join(mismatches)
                )

            final_counts = dict(after)

        report: Dict[str, Any] = {
            "status": "migrated",
            "started_at": started_at,
            "completed_at": _utc_iso(),
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "transaction": "single-postgresql-commit" if is_postgres else "sqlite-test-compat",
            "target": target_schema,
            "allow_nonempty": bool(allow_nonempty),
            "target_rows_before": nonempty_before,
            "target_rows_after": final_counts,
            "source": {
                "sqlite": str(sqlite_path),
                "sqlite_snapshot": str(sqlite_snapshot),
                "sqlite_snapshot_sha256": sqlite_digest,
                "jobs_file": str(jobs_file),
                "jobs_snapshot": str(jobs_snapshot) if jobs_snapshot else None,
                "jobs_snapshot_sha256": jobs_digest,
                "raw_dir": str(raw_dir),
                "kg_dir": str(kg_dir),
            },
            "relational_rows": relational_counts,
            "jobs": {
                "sql_terminal_rows": sql_terminal_jobs,
                "json_terminal_rows": len(json_jobs),
                "json_inserted": json_inserted,
                "json_duplicates": json_duplicates,
                "worker_heartbeats_ignored": True,
            },
            "chroma": {**chroma_snapshot, **chroma_report, "bm25": "rebuilt-from-migrated-text"},
            "raw_documents": {
                "blobs": raw_report["blobs"],
                "bytes": raw_report["bytes"],
                "skipped": raw_report["skipped"],
            },
            "knowledge_graph": graph_report,
            "rollback": (
                "源 SQLite/Chroma/raw/KG 文件未被修改。若尚未切换写入，可继续用旧配置启动；"
                "若已启动共享库写入，只能从迁移前备份/数据库 PITR 恢复，不能直接回切旧单机数据。"
            ),
        }
        manifest = _write_manifest(snapshot_dir, stamp, report)
        report["manifest"] = str(manifest)
        return report
    finally:
        if source_engine is not None:
            source_engine.dispose()
        if owned_engine:
            target_engine.dispose()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="将本地 SQLite、Chroma、原文与知识图谱原子迁移到共享 PostgreSQL"
    )
    parser.add_argument("--sqlite", required=True, help="本地业务 SQLite 数据库")
    parser.add_argument("--database-url", required=True, help="空的目标 PostgreSQL DATABASE_URL")
    parser.add_argument("--snapshot-dir", required=True, help="备份快照与迁移清单目录")
    parser.add_argument("--chroma-dir", help="本地 Chroma 持久化目录，默认 SQLite 同级的 chroma_db")
    parser.add_argument("--raw-dir", help="本地原文目录，默认 SQLite 同级的 raw")
    parser.add_argument("--kg-dir", help="本地 kg_*.db 所在目录，默认 SQLite 所在目录")
    parser.add_argument("--jobs-file", help="本地 ingest_jobs.json，默认 SQLite 同级的 ingest_jobs.json")
    parser.add_argument(
        "--allow-nonempty",
        action="store_true",
        help="允许向已有目标库合并互不冲突的数据；默认要求全部目标业务表为空",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="本地原文缺失、默认知识库缺失或声明的 Chroma collection 缺失时直接失败",
    )
    parser.add_argument("--chroma-batch-size", type=int, default=512)
    parser.add_argument(
        "--kg-default-tenant",
        default="default",
        help="兼容旧 data/kg.db 时使用的 tenant_id",
    )
    return parser


def main() -> int:
    args = _build_parser().parse_args()
    try:
        report = migrate_to_shared_postgres(
            sqlite_path=Path(args.sqlite),
            database_url=args.database_url,
            snapshot_dir=Path(args.snapshot_dir),
            chroma_dir=Path(args.chroma_dir) if args.chroma_dir else None,
            raw_dir=Path(args.raw_dir) if args.raw_dir else None,
            kg_dir=Path(args.kg_dir) if args.kg_dir else None,
            jobs_file=Path(args.jobs_file) if args.jobs_file else None,
            allow_nonempty=args.allow_nonempty,
            strict=args.strict,
            chroma_batch_size=args.chroma_batch_size,
            kg_default_tenant=args.kg_default_tenant,
        )
    except Exception as exc:  # noqa: BLE001
        print(
            json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False),
            file=sys.stderr,
        )
        return 2
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
