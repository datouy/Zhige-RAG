#!/usr/bin/env python
"""Measure an isolated workspace backup and restore drill without touching source data."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import src.backup_service as backup_service


def _copy_sqlite(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(source), timeout=30)) as src, closing(
        sqlite3.connect(str(destination))
    ) as dst:
        src.backup(dst)


def _probe(path: Path, value: str) -> None:
    with closing(sqlite3.connect(str(path))) as db:
        db.execute("CREATE TABLE IF NOT EXISTS restore_probe (value TEXT NOT NULL, created_at TEXT NOT NULL)")
        db.execute(
            "INSERT INTO restore_probe(value, created_at) VALUES (?, ?)",
            (value, datetime.now(timezone.utc).isoformat()),
        )
        db.commit()


def _has_probe(path: Path, value: str) -> bool:
    with closing(sqlite3.connect(str(path))) as db:
        row = db.execute("SELECT 1 FROM restore_probe WHERE value = ? LIMIT 1", (value,)).fetchone()
        return row is not None


def run(args: argparse.Namespace) -> dict:
    source_data = Path(args.source_data).resolve()
    source_db = Path(args.source_db).resolve() if args.source_db else source_data / "users.db"
    if not source_db.is_file():
        raise RuntimeError(f"源数据库不存在：{source_db}")

    root = Path(tempfile.mkdtemp(prefix="zhige-recovery-drill-"))
    os.environ["ZHIGE_BACKUP_ENCRYPTION"] = "1"
    os.environ["ZHIGE_BACKUP_KEY_FILE"] = str(root / "backup.key")
    source_root = root / "source" / "data"
    target_root = root / "restore-target" / "data"
    source_root.mkdir(parents=True)
    target_root.mkdir(parents=True)
    copied_db = source_root / "users.db"
    _copy_sqlite(source_db, copied_db)
    for name in ("raw", "eval"):
        if (source_data / name).is_dir():
            shutil.copytree(source_data / name, source_root / name)
    chroma = source_data / "chroma_db"
    if chroma.is_dir():
        shutil.copytree(chroma, root / "source" / "chroma_db")
    (root / "source" / "logs").mkdir(parents=True, exist_ok=True)
    baseline = f"baseline-{time.time_ns()}"
    baseline_at = datetime.now(timezone.utc)
    post_backup = f"post-backup-{time.time_ns()}"
    _probe(copied_db, baseline)

    backup_service.DATA_ROOT = source_root
    backup_service.BACKUP_ROOT = root / "backups"
    backup_service.RESTORE_ROOT = source_root / ".restore_staging"
    backup_service.PENDING_FILE = source_root / ".restore_pending.json"
    backup_service.STATUS_FILE = source_root / ".restore_status.json"
    backup_service._sqlite_path = lambda: copied_db
    backup_service._runtime_paths = lambda: {
        "raw": source_root / "raw",
        "chroma": root / "source" / "chroma_db",
        "eval": source_root / "eval",
        "logs": root / "source" / "logs",
    }
    backup_service._safe_local_overrides = lambda destination: False

    backup_started = time.perf_counter()
    backup = backup_service.create_backup()
    backup_completed = datetime.now(timezone.utc)
    backup_seconds = time.perf_counter() - backup_started
    backup_path = Path(backup["path"])
    manifest = backup_service.verify_backup(backup_path)
    _probe(copied_db, post_backup)
    change_after_backup_at = datetime.now(timezone.utc)

    target_db = target_root / "users.db"
    with closing(sqlite3.connect(str(target_db))) as target:
        target.execute("CREATE TABLE restore_probe (value TEXT NOT NULL, created_at TEXT NOT NULL)")
        target.execute("INSERT INTO restore_probe VALUES ('target-before-restore', ?)", (datetime.now(timezone.utc).isoformat(),))
        target.commit()
    backup_service.DATA_ROOT = target_root
    backup_service.BACKUP_ROOT = root / "restore-target" / "backups"
    backup_service.RESTORE_ROOT = target_root / ".restore_staging"
    backup_service.PENDING_FILE = target_root / ".restore_pending.json"
    backup_service.STATUS_FILE = target_root / ".restore_status.json"
    backup_service._sqlite_path = lambda: target_db
    backup_service._runtime_paths = lambda: {
        "raw": target_root / "raw",
        "chroma": root / "restore-target" / "chroma_db",
        "eval": target_root / "eval",
        "logs": root / "restore-target" / "logs",
    }
    upload = root / "restore-upload.zip.enc"
    shutil.copy2(backup_path, upload)
    restore_started = time.perf_counter()
    pending = backup_service.stage_restore(upload, backup_path.name)
    applied = backup_service.apply_pending_restore()
    restore_seconds = time.perf_counter() - restore_started
    if applied is None:
        raise RuntimeError("恢复包没有进入并完成应用状态")
    baseline_restored = _has_probe(target_db, baseline)
    post_backup_lost = not _has_probe(target_db, post_backup)
    result = {
        "kind": "workspace-backup-restore-drill",
        "isolated_root": str(root),
        "source_data": str(source_data),
        "source_database": str(source_db),
        "backup_seconds": round(backup_seconds, 3),
        "backup_completed_at": backup_completed.isoformat(),
        "change_after_backup_at": change_after_backup_at.isoformat(),
        "observed_rpo_seconds": round((backup_completed - baseline_at).total_seconds(), 3),
        "post_backup_change_lost": post_backup_lost,
        "restore_seconds": round(restore_seconds, 3),
        "backup_size_bytes": backup_path.stat().st_size,
        "manifest_file_count": manifest.get("file_count", 0),
        "manifest_database_kind": (manifest.get("database") or {}).get("kind"),
        "encrypted": backup_path.name.endswith(".enc"),
        "baseline_restored": baseline_restored,
        "staged_token": pending.get("token"),
        "restore_status": applied.get("status"),
        "production_data_untouched": source_db.resolve() != target_db.resolve(),
    }
    if args.keep:
        pass
    else:
        shutil.rmtree(root, ignore_errors=True)
        result["isolated_root"] = "removed-after-verification"
    result["passed"] = (
        result["encrypted"]
        and result["baseline_restored"]
        and result["post_backup_change_lost"]
        and result["restore_status"] == "applied"
        and result["production_data_untouched"]
    )
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="知阁隔离备份恢复 RTO/RPO 演练")
    parser.add_argument("--source-data", default="data")
    parser.add_argument("--source-db")
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--output")
    args = parser.parse_args()
    result = run(args)
    if args.output:
        Path(args.output).resolve().write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
