#!/usr/bin/env python
"""Authenticated multi-replica soak test with latency and replica health evidence."""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def parse_duration(value: str) -> float:
    text = str(value or "").strip().lower()
    units = {"s": 1, "m": 60, "h": 3600}
    try:
        if text[-1:] in units:
            seconds = float(text[:-1]) * units[text[-1]]
        else:
            seconds = float(text)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError("时长格式应为 30s、2m、2h 或 8h") from exc
    if seconds <= 0:
        raise argparse.ArgumentTypeError("时长必须大于 0")
    return seconds


def _percentile(values: list[float], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, math.ceil(len(ordered) * percentile) - 1))
    return ordered[index]


def _request(
    base_url: str,
    path: str,
    *,
    cookie: str,
    timeout: float,
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body else None
    headers = {"User-Agent": "zhige-soak/1.0", "Accept": "application/json"}
    if cookie:
        headers["Cookie"] = cookie
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        base_url.rstrip("/") + path, data=data, headers=headers, method="POST" if data else "GET"
    )
    started = time.perf_counter()
    try:
        with _DIRECT_OPENER.open(request, timeout=timeout) as response:
            payload = response.read()
            status = int(response.status)
            error = ""
    except urllib.error.HTTPError as exc:
        payload = exc.read()
        status = int(exc.code)
        error = payload[:500].decode("utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001
        payload = b""
        status = 0
        error = str(exc)[:500]
    return {
        "at": datetime.now(timezone.utc).isoformat(),
        "base_url": base_url,
        "path": path,
        "status": status,
        "latency_ms": round((time.perf_counter() - started) * 1000, 2),
        "error": error,
        "response_bytes": len(payload),
    }


def _login(base_url: str, login: str, password: str, timeout: float) -> str:
    request = urllib.request.Request(
        base_url.rstrip("/") + "/api/v1/team/login",
        data=json.dumps({"login": login, "password": password}).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "zhige-soak/1.0"},
        method="POST",
    )
    with _DIRECT_OPENER.open(request, timeout=timeout) as response:
        cookies = response.headers.get_all("Set-Cookie") or []
    pairs = []
    for header in cookies:
        first = header.split(";", 1)[0].strip()
        if "=" in first:
            pairs.append(first)
    if not pairs:
        raise RuntimeError("登录成功但服务未返回会话 Cookie")
    return "; ".join(pairs)


def _docker_restart_counts(containers: list[str]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for name in containers:
        try:
            completed = subprocess.run(
                ["docker", "inspect", "--format", "{{json .State}}", name],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            state = json.loads(completed.stdout) if completed.returncode == 0 else {}
            result[name] = {
                "restart_count": int(state.get("RestartCount") or 0),
                "running": bool(state.get("Running")),
                "status": state.get("Status") or "unavailable",
                "oom_killed": bool(state.get("OOMKilled")),
            }
        except Exception as exc:  # noqa: BLE001
            result[name] = {"error": str(exc)[:300]}
    return result


def _bucket(status: int) -> str:
    if status == 0:
        return "transport"
    if status < 400:
        return "success"
    if status < 500:
        return "client"
    return "server"


def run(args: argparse.Namespace) -> dict[str, Any]:
    bases = list(dict.fromkeys(args.base_url))
    cookie = args.cookie.strip()
    if not cookie and args.login:
        cookie = _login(bases[0], args.login, args.password, args.timeout)
    if not cookie:
        raise RuntimeError("必须提供 --cookie 或 --login/--password 才能执行认证长稳")

    before = _docker_restart_counts(args.container)
    started_wall = time.time()
    started = time.monotonic()
    deadline = started + args.duration
    interval = max(0.05, args.interval)
    samples: list[dict[str, Any]] = []
    health: list[dict[str, Any]] = []
    next_health = started
    index = 0
    print(
        f"soak start duration={args.duration:.0f}s replicas={len(bases)} interval={interval:.2f}s",
        flush=True,
    )
    while time.monotonic() < deadline:
        base = bases[index % len(bases)]
        result = _request(
            base,
            "/api/v1/search",
            cookie=cookie,
            timeout=args.timeout,
            body={"query": args.query, "top_k": args.top_k},
        )
        result["kind"] = "search"
        result["replica_index"] = index % len(bases)
        samples.append(result)
        if time.monotonic() >= next_health:
            for health_base in bases:
                probe = _request(health_base, "/api/health", cookie="", timeout=min(10.0, args.timeout))
                probe["kind"] = "health"
                health.append(probe)
            next_health = time.monotonic() + args.health_interval
        index += 1
        if index % max(1, math.ceil(60 / interval)) == 0:
            elapsed = time.monotonic() - started
            print(f"soak progress {elapsed:.0f}/{args.duration:.0f}s requests={len(samples)}", flush=True)
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(interval, remaining))

    after = _docker_restart_counts(args.container)
    latencies = [float(item["latency_ms"]) for item in samples if item["status"] > 0]
    buckets = {"success": 0, "client": 0, "server": 0, "transport": 0}
    for item in samples:
        buckets[_bucket(int(item["status"]))] += 1
    per_replica = {
        base: {
            "requests": sum(1 for item in samples if item["base_url"] == base),
            "failures": sum(
                1
                for item in samples
                if item["base_url"] == base
                and (int(item["status"]) == 0 or int(item["status"]) >= 400)
            ),
        }
        for base in bases
    }
    restarted = {
        name: {
            "before": before.get(name, {}),
            "after": after.get(name, {}),
        }
        for name in args.container
        if before.get(name, {}).get("restart_count") != after.get(name, {}).get("restart_count")
        or after.get(name, {}).get("running") is False
    }
    summary = {
        "kind": "zhige-multi-replica-soak",
        "started_at": datetime.fromtimestamp(started_wall, tz=timezone.utc).isoformat(),
        "completed_at": datetime.now(timezone.utc).isoformat(),
        "duration_requested_s": args.duration,
        "duration_actual_s": round(time.monotonic() - started, 3),
        "replicas": bases,
        "requests": len(samples),
        "successes": buckets["success"],
        "success_ratio": round(buckets["success"] / len(samples), 5) if samples else 0.0,
        "client_errors": buckets["client"],
        "server_errors": buckets["server"],
        "transport_errors": buckets["transport"],
        "p50_ms": round(_percentile(latencies, 0.50), 2),
        "p95_ms": round(_percentile(latencies, 0.95), 2),
        "p99_ms": round(_percentile(latencies, 0.99), 2),
        "max_ms": round(max(latencies), 2) if latencies else 0.0,
        "per_replica": per_replica,
        "health_checks": len(health),
        "health_failures": sum(1 for item in health if int(item["status"]) != 200),
        "container_restarts_or_down": restarted,
        "passed": (
            buckets["success"] == len(samples)
            and all(item["status"] == 200 for item in health)
            and not restarted
        ),
    }
    if args.output:
        output = Path(args.output).resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps({**summary, "samples": samples, "health_samples": health}, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.csv:
        csv_path = Path(args.csv).resolve()
        csv_path.parent.mkdir(parents=True, exist_ok=True)
        with csv_path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=["at", "kind", "base_url", "path", "status", "latency_ms", "response_bytes", "error", "replica_index"])
            writer.writeheader()
            for item in samples:
                writer.writerow({key: item.get(key, "") for key in writer.fieldnames})
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="知阁多副本认证长稳测试")
    parser.add_argument("--base-url", action="append", default=[], help="可重复传入多个 API 副本")
    parser.add_argument("--duration", type=parse_duration, default="2h")
    parser.add_argument("--interval", type=float, default=1.0)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--health-interval", type=float, default=30.0)
    parser.add_argument("--query", default="一线城市差旅住宿每晚的报销上限是多少？")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--cookie", default=os.getenv("ZHIGE_SOAK_COOKIE", ""))
    parser.add_argument("--login", default=os.getenv("ZHIGE_SOAK_LOGIN", ""))
    parser.add_argument("--password", default=os.getenv("ZHIGE_SOAK_PASSWORD", ""))
    parser.add_argument("--container", action="append", default=[])
    parser.add_argument("--output")
    parser.add_argument("--csv")
    args = parser.parse_args()
    if not args.base_url:
        args.base_url = ["http://127.0.0.1:18000", "http://127.0.0.1:18001"]
    if not args.container:
        args.container = ["zhige-ha-api-1-1", "zhige-ha-api-2-1"]
    summary = run(args)
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if summary["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
