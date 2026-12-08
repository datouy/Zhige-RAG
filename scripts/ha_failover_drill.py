#!/usr/bin/env python
"""Exercise Redis Sentinel failover while both API replicas carry traffic."""
from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import httpx


def _load_env(path: Path) -> None:
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key, value)


def _login(client: httpx.Client, base: str, env_path: Path) -> None:
    password = os.getenv("ZHIGE_TEST_ADMIN_PASSWORD", "")
    bootstrap = os.getenv("ZHIGE_BOOTSTRAP_TOKEN", "")
    if not password:
        password = "Adm_" + uuid.uuid4().hex
        with env_path.open("a", encoding="utf-8") as handle:
            handle.write(f"\nZHIGE_TEST_ADMIN_PASSWORD={password}\n")
    if bootstrap:
        response = client.post(
            f"{base}/api/v1/team/bootstrap",
            json={
                "username": "ha-admin",
                "email": "ha-admin@example.test",
                "password": password,
                "bootstrap_token": bootstrap,
            },
        )
        if response.status_code < 400:
            return
    response = client.post(
        f"{base}/api/v1/team/login",
        json={"login": "ha-admin", "password": password},
    )
    response.raise_for_status()


def _container_ip(container: str) -> str:
    result = subprocess.run(
        ["docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", container],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _sentinel_master(sentinel: str, service: str) -> tuple[str, int]:
    result = subprocess.run(
        [
            "docker",
            "exec",
            sentinel,
            "redis-cli",
            "-p",
            "26379",
            "SENTINEL",
            "get-master-addr-by-name",
            service,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if len(lines) < 2:
        raise RuntimeError(f"Sentinel returned an invalid master address: {result.stdout!r}")
    return lines[0], int(lines[1])


def _wait_for(condition: Any, seconds: float, description: str) -> Any:
    deadline = time.monotonic() + seconds
    last: Any = None
    while time.monotonic() < deadline:
        try:
            last = condition()
            if last:
                return last
        except Exception as exc:  # noqa: BLE001
            last = exc
        time.sleep(0.5)
    raise RuntimeError(f"timed out waiting for {description}: {last}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", required=True)
    parser.add_argument("--api-1", default="http://127.0.0.1:18000")
    parser.add_argument("--api-2", default="http://127.0.0.1:18001")
    parser.add_argument("--master-container", default="zhige-ha-redis-master-1")
    parser.add_argument("--replica-container", default="zhige-ha-redis-replica-1")
    parser.add_argument("--sentinel-container", default="zhige-ha-redis-sentinel-1-1")
    parser.add_argument("--service", default="zhige-master")
    parser.add_argument("--fault-seconds", type=float, default=6.0)
    parser.add_argument("--recovery-seconds", type=float, default=12.0)
    args = parser.parse_args()
    env_path = Path(args.env_file)
    _load_env(env_path)

    old_master = _sentinel_master(args.sentinel_container, args.service)
    candidates = (args.master_container, args.replica_container)
    active_containers = {
        container: _container_ip(container)
        for container in candidates
    }
    if old_master[0] not in active_containers.values():
        raise RuntimeError(f"Sentinel master {old_master} matches no Redis container")
    old_container = next(
        container
        for container, address in active_containers.items()
        if address == old_master[0]
    )
    old_ip = old_master[0]

    login_client = httpx.Client(timeout=20.0, follow_redirects=True)
    _login(login_client, args.api_1, env_path)
    cookie = dict(login_client.cookies)
    login_client.close()

    stop = threading.Event()
    results: list[dict[str, Any]] = []
    lock = threading.Lock()

    def traffic(base: str, worker: int) -> None:
        client = httpx.Client(timeout=8.0, cookies=cookie)
        sequence = 0
        while not stop.is_set():
            started = time.perf_counter()
            status = 0
            error = ""
            try:
                response = client.get(f"{base}/api/v1/kb")
                status = response.status_code
                if status >= 400:
                    error = response.text[:160]
            except Exception as exc:  # noqa: BLE001
                error = str(exc)[:160]
            elapsed = (time.perf_counter() - started) * 1000
            with lock:
                results.append(
                    {
                        "api": base,
                        "worker": worker,
                        "at": time.time(),
                        "status": status,
                        "latency_ms": elapsed,
                        "error": error,
                    }
                )
            sequence += 1
            time.sleep(max(0.0, 0.2 - elapsed / 1000))
        client.close()

    threads = [
        threading.Thread(target=traffic, args=(base, index), daemon=True)
        for index, base in enumerate((args.api_1, args.api_2, args.api_1, args.api_2))
    ]
    for thread in threads:
        thread.start()
    time.sleep(2.0)

    started = time.time()
    subprocess.run(["docker", "pause", old_container], check=True, capture_output=True)
    try:
        new_master = _wait_for(
            lambda: (
                master
                if (master := _sentinel_master(args.sentinel_container, args.service))[0]
                != old_ip
                else None
            ),
            args.fault_seconds + 20.0,
            "Sentinel promotion",
        )
        promotion_seconds = time.time() - started
        time.sleep(args.fault_seconds)
    finally:
        subprocess.run(["docker", "unpause", old_container], check=True, capture_output=True)

    recovery_started = time.time()
    _wait_for(
        lambda: _sentinel_master(args.sentinel_container, args.service) == new_master,
        20.0,
        "Sentinel stable master",
    )
    time.sleep(args.recovery_seconds)
    stop.set()
    for thread in threads:
        thread.join(timeout=10)

    statuses = [int(item["status"]) for item in results]
    successes = sum(status == 200 for status in statuses)
    client_errors = sum(400 <= status < 500 for status in statuses)
    server_errors = sum(status >= 500 for status in statuses)
    transport_errors = sum(status == 0 for status in statuses)
    latencies = [float(item["latency_ms"]) for item in results if item["status"] == 200]
    recovery_results = [
        item for item in results if item["at"] >= recovery_started + args.recovery_seconds - 3.0
    ]
    recovered = bool(recovery_results) and all(item["status"] == 200 for item in recovery_results)
    report = {
        "requests": len(results),
        "successes": successes,
        "success_ratio": round(successes / max(1, len(results)), 4),
        "client_errors": client_errors,
        "server_errors": server_errors,
        "transport_errors": transport_errors,
        "p50_ms": round(statistics.median(latencies), 2) if latencies else None,
        "p99_ms": (
            round(sorted(latencies)[max(0, int(len(latencies) * 0.99) - 1)], 2)
            if latencies
            else None
        ),
        "old_master": f"{old_master[0]}:{old_master[1]}",
        "old_master_container": old_container,
        "new_master": f"{new_master[0]}:{new_master[1]}",
        "promotion_seconds": round(promotion_seconds, 2),
        "recovered": recovered,
    }
    print(json.dumps(report, ensure_ascii=False))
    if not recovered or server_errors or transport_errors > len(results) * 0.1:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
