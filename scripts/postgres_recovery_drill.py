#!/usr/bin/env python
"""Exercise a real PostgreSQL logical backup/restore and measure RTO/RPO.

The drill runs against the disposable HA stack named by an env file. It creates
a small probe table, backs up the complete database, inserts a post-backup row,
restores the dump into a separate database, and proves that the post-backup row
is absent. Temporary databases/tables are removed even when the drill fails.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _load_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value
    return values


def _identifier(value: str, name: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
        raise ValueError(f"{name} must be a simple SQL identifier")
    return value


def _docker(container: str, values: dict[str, str], *command: str) -> list[str]:
    del values
    return ["docker", "exec", "-i", "-e", "PGPASSWORD", container, *command]


def _run(
    command: list[str],
    *,
    values: dict[str, str],
    stdout: Any = subprocess.PIPE,
    timeout: float = 300,
) -> subprocess.CompletedProcess[bytes]:
    env = dict(os.environ)
    env["PGPASSWORD"] = values["POSTGRES_PASSWORD"]
    completed = subprocess.run(
        command,
        stdout=stdout,
        stderr=subprocess.PIPE,
        env=env,
        timeout=timeout,
        check=False,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or b"").decode("utf-8", errors="replace")[-2000:]
        raise RuntimeError(f"command failed ({command[0]} {command[-1]}): {detail}")
    return completed


def _psql(
    container: str,
    values: dict[str, str],
    database: str,
    sql: str,
) -> str:
    completed = _run(
        _docker(
            container,
            values,
            "psql",
            "-h",
            "127.0.0.1",
            "-U",
            values["POSTGRES_USER"],
            "-d",
            database,
            "-Atqc",
            sql,
        ),
        values=values,
    )
    return completed.stdout.decode("utf-8", errors="replace").strip()


def run(args: argparse.Namespace) -> dict[str, Any]:
    values = _load_env(Path(args.env_file).resolve())
    required = ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB")
    missing = [key for key in required if not values.get(key)]
    if missing:
        raise ValueError(f"missing env values: {', '.join(missing)}")
    source_db = _identifier(values["POSTGRES_DB"], "POSTGRES_DB")
    container = args.postgres_container
    drill_id = uuid.uuid4().hex[:12]
    target_db = _identifier(f"zhige_recovery_{drill_id}", "target database")
    probe_table = _identifier(f"recovery_drill_{drill_id}", "probe table")
    baseline = f"baseline-{drill_id}"
    after_backup = f"after-backup-{drill_id}"
    output = Path(args.output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    dump_path = output.with_suffix(output.suffix + ".dump")
    source_ready = False
    target_created = False
    target_stopped = False
    result: dict[str, Any] | None = None

    try:
        _psql(container, values, source_db, f"CREATE TABLE {probe_table} (value text PRIMARY KEY)")
        source_ready = True
        _psql(container, values, source_db, f"INSERT INTO {probe_table} VALUES ('{baseline}')")

        backup_started = time.perf_counter()
        with dump_path.open("wb") as stream:
            _run(
                _docker(
                    container,
                    values,
                    "pg_dump",
                    "-h",
                    "127.0.0.1",
                    "-U",
                    values["POSTGRES_USER"],
                    "-d",
                    source_db,
                    "--format=custom",
                    "--compress=6",
                    "--no-owner",
                    "--no-privileges",
                ),
                values=values,
                stdout=stream,
            )
        backup_seconds = time.perf_counter() - backup_started
        backup_completed_at = datetime.now(timezone.utc)
        _psql(container, values, source_db, f"INSERT INTO {probe_table} VALUES ('{after_backup}')")
        change_at = datetime.now(timezone.utc)

        _psql(container, values, "postgres", f"CREATE DATABASE {target_db} TEMPLATE template0")
        target_created = True
        restore_started = time.perf_counter()
        with dump_path.open("rb") as stream:
            process = subprocess.run(
                _docker(
                    container,
                    values,
                    "pg_restore",
                    "-h",
                    "127.0.0.1",
                    "-U",
                    values["POSTGRES_USER"],
                    "-d",
                    target_db,
                    "--no-owner",
                    "--no-privileges",
                    "--exit-on-error",
                ),
                stdin=stream,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env={**os.environ, "PGPASSWORD": values["POSTGRES_PASSWORD"]},
                timeout=args.timeout,
                check=False,
            )
        restore_seconds = time.perf_counter() - restore_started
        if process.returncode != 0:
            detail = process.stderr.decode("utf-8", errors="replace")[-2500:]
            raise RuntimeError(f"pg_restore failed: {detail}")

        restored_baseline = _psql(
            container,
            values,
            target_db,
            f"SELECT count(*) FROM {probe_table} WHERE value = '{baseline}'",
        )
        restored_after = _psql(
            container,
            values,
            target_db,
            f"SELECT count(*) FROM {probe_table} WHERE value = '{after_backup}'",
        )
        row_counts = _psql(
            container,
            values,
            target_db,
            "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'",
        )
        result = {
            "kind": "postgresql-logical-backup-restore-drill",
            "source_database": source_db,
            "target_database_was_isolated": target_created,
            "backup_seconds": round(backup_seconds, 3),
            "backup_completed_at": backup_completed_at.isoformat(),
            "change_after_backup_at": change_at.isoformat(),
            "observed_rpo_seconds": round((change_at - backup_completed_at).total_seconds(), 3),
            "restore_seconds": round(restore_seconds, 3),
            "backup_size_bytes": dump_path.stat().st_size,
            "restored_public_table_count": int(row_counts or "0"),
            "baseline_restored": restored_baseline == "1",
            "post_backup_change_lost": restored_after == "0",
            "source_probe_cleaned": False,
            "target_database_cleaned": False,
            "passed": False,
        }
    finally:
        if target_created:
            try:
                _psql(
                    container,
                    values,
                    "postgres",
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    f"WHERE datname = '{target_db}' AND pid <> pg_backend_pid()",
                )
                _psql(container, values, "postgres", f"DROP DATABASE IF EXISTS {target_db}")
                target_stopped = True
            except Exception:
                target_stopped = False
        if source_ready:
            try:
                _psql(container, values, source_db, f"DROP TABLE IF EXISTS {probe_table}")
            except Exception:
                pass
        if not args.keep_dump:
            dump_path.unlink(missing_ok=True)

    if result is None:
        raise RuntimeError("recovery drill did not produce a result")
    result["source_probe_cleaned"] = not _psql(
        container,
        values,
        source_db,
        f"SELECT to_regclass('public.{probe_table}') IS NULL",
    ) == "f"
    result["target_database_cleaned"] = target_stopped
    result["passed"] = all(
        result[key]
        for key in (
            "baseline_restored",
            "post_backup_change_lost",
            "source_probe_cleaned",
            "target_database_cleaned",
        )
    )
    result["completed_at"] = datetime.now(timezone.utc).isoformat()
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.keep_dump:
        result["dump_file"] = str(dump_path)
    else:
        dump_path.unlink(missing_ok=True)
    result["report"] = str(output)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="真实 PostgreSQL 备份恢复 RTO/RPO 演练")
    parser.add_argument("--env-file", required=True)
    parser.add_argument("--postgres-container", default="zhige-ha-postgres-1")
    parser.add_argument("--output", default="data/postgres-recovery-drill-report.json")
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument("--keep-dump", action="store_true")
    args = parser.parse_args()
    result = run(args)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
